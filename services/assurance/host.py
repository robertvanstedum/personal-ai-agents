"""Staging host for SA39-D1, SA-001 and wave 2 intake (INIT-0039). No public routes or runtime grants.

Each application sees only its read-only socket directory. The private control
socket, assessment history and mounted credentials stay inside the worker.
"""
import json
import os
from pathlib import Path
import re
import signal
import socketserver
import threading
from contextlib import ExitStack

from .channel import send_message
from .gateway import GatewayJudge
from .standing import Standing
from .worker import Worker

SA001_OPS = ("sa001_submit", "sa001_status", "sa001_result")
SA002_OPS = ("sa002_submit", "sa002_status", "sa002_result")
SA003_OPS = ("sa003_submit", "sa003_status", "sa003_result")
SA004_OPS = ("sa004_submit", "sa004_status", "sa004_result")
SA005_OPS = ("sa005_submit", "sa005_status", "sa005_result")
SA006_OPS = ("sa006_submit", "sa006_status", "sa006_result")
SA007_OPS = ("sa007_submit", "sa007_status", "sa007_result")
SA008_OPS = ("sa008_submit", "sa008_status", "sa008_result")
SA009_OPS = ("sa009_submit", "sa009_status", "sa009_result")
SA010_OPS = ("sa010_submit", "sa010_status", "sa010_result")
SA011_OPS = ("sa011_submit", "sa011_status", "sa011_result")
SA39_OPS = ("sa_submit", "sa_status", "sa_result")
LIVE_OPS = ("live_submit", "live_status", "live_result")
REQUEST = re.compile(r"^[a-f0-9]{32}$")
DUE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
SA001_FIXTURES = {f"c0{i}" for i in range(1, 9)}
SA002_FIXTURES = {f"s2c0{i}" for i in range(1, 9)}
SA003_FIXTURES = {f"s3c0{i}" for i in range(1, 9)}
SA004_FIXTURES = {f"s4c0{i}" for i in range(1, 9)}
SA005_FIXTURES = {f"s5c0{i}" for i in range(1, 9)}
SA006_FIXTURES = {f"s6c0{i}" for i in range(1, 9)}
SA007_FIXTURES = {f"s7c0{i}" for i in range(1, 9)}
SA008_FIXTURES = {f"s8c0{i}" for i in range(1, 9)}
SA009_FIXTURES = {f"s9c0{i}" for i in range(1, 9)}
SA010_FIXTURES = {f"s10c0{i}" for i in range(1, 9)}
SA011_FIXTURES = {f"s11c0{i}" for i in range(1, 9)}
WAVE2 = {
    "sa002": {"scenario": "SA-002", "edition": 1, "fixtures": SA002_FIXTURES, "label": "SA-002"},
    "sa003": {"scenario": "SA-003", "edition": 1, "fixtures": SA003_FIXTURES, "label": "SA-003"},
    "sa004": {"scenario": "SA-004", "edition": 1, "fixtures": SA004_FIXTURES, "label": "SA-004"},
    "sa005": {"scenario": "SA-005", "edition": 1, "fixtures": SA005_FIXTURES, "label": "SA-005"},
    "sa006": {"scenario": "SA-006", "edition": 1, "fixtures": SA006_FIXTURES, "label": "SA-006"},
    "sa007": {"scenario": "SA-007", "edition": 1, "fixtures": SA007_FIXTURES, "label": "SA-007"},
    "sa008": {"scenario": "SA-008", "edition": 1, "fixtures": SA008_FIXTURES, "label": "SA-008"},
    "sa009": {"scenario": "SA-009", "edition": 1, "fixtures": SA009_FIXTURES, "label": "SA-009"},
    "sa010": {"scenario": "SA-010", "edition": 1, "fixtures": SA010_FIXTURES, "label": "SA-010"},
    "sa011": {"scenario": "SA-011", "edition": 1, "fixtures": SA011_FIXTURES, "label": "SA-011"},
}
REPLAY_SUBMIT = tuple(f"{prefix}_submit" for prefix in WAVE2)
REPLAY_READ = tuple(f"{prefix}_{kind}" for prefix in WAVE2 for kind in ("status", "result"))


def _summary(item, result):
    cutoff = (result or {}).get("cutoff") or {}
    chat = (cutoff.get("chat_persistence") or {}).get("grade")
    rule = (cutoff.get("confirmation_rule") or {}).get("grade")
    thread = (cutoff.get("thread_storage") or {}).get("grade")
    lines = [
        "evidence_kind=replay",
        "scenario=SA-001 edition=2",
        f"fixture={item.get('fixture_id')}",
        f"origin={item.get('origin')}",
        f"thread_storage={thread}",
        f"chat_persistence={chat}",
        f"confirmation_rule={rule}",
        f"consequence={item.get('result', {}).get('consequence') if isinstance(item.get('result'), dict) else (result or {}).get('consequence')}",
        "This is a sealed SA-001 replay, not live MC or CoS judgment.",
    ]
    if item.get("due_at"):
        lines.insert(4, f"due_at={item.get('due_at')}")
    if item.get("error"):
        lines.append(f"error={item['error']}")
    return "\n".join(str(line) for line in lines)


def _sa001(state, msg, partner):
    op = msg["op"]
    rid = msg["request_id"]
    if op == "sa001_submit":
        body = {
            "request_id": rid,
            "scenario": "SA-001",
            "edition": 2,
            "fixture_id": msg["fixture_id"],
            "origin": msg["origin"],
            "reason": f"{partner} {msg['origin']} SA-001",
            "due_at": msg.get("due_at"),
        }
        admitted = send_message(state, {"op": "submit", "request": body})
        if not isinstance(admitted, dict) or admitted.get("ok") is not True:
            return {"ok": False, "request_id": rid, "status": "blocked", "summary": "SA-001 was not admitted."}
        item = admitted.get("item") or {}
        send_message(state, {"op": "wake"})
        return {"ok": True, "request_id": rid, "status": item.get("status") or "queued", "receipt_id": item.get("receipt_id")}
    loaded = send_message(state, {"op": "status" if op == "sa001_status" else "result", "request_id": rid})
    if not isinstance(loaded, dict) or loaded.get("ok") is not True:
        return {"ok": False, "request_id": rid, "status": "blocked", "summary": "SA-001 receipt was not found."}
    item = loaded.get("item") or {}
    reply = {"ok": True, "request_id": rid, "status": item.get("status"), "receipt_id": item.get("receipt_id")}
    if op == "sa001_result":
        reply["summary"] = _summary(item, loaded.get("result") or item.get("result"))
    return reply


def _wave2_summary(item, result, label):
    cutoff = (result or {}).get("cutoff") or {}
    lines = [
        "evidence_kind=replay",
        f"scenario={label} edition=1",
        f"fixture={item.get('fixture_id')}",
        f"origin={item.get('origin')}",
    ]
    for key in (
        "technical_scan",
        "technical_citation",
        "technical_commitment",
        "technical_delivery",
        "technical_single_request",
        "technical_record",
        "technical_draft",
        "technical_research",
        "technical_review_pin",
        "technical_diff_pin",
        "technical_approval",
        "technical_reconcile",
        "technical_receipt",
        "technical_selection",
        "technical_duplicate",
        "technical_source",
        "technical_dive",
        "technical_language",
        "technical_correction",
        "technical_review",
        "technical_verification",
        "technical_owner",
        "content",
        "judgment",
        "realized_outcome",
    ):
        finding = cutoff.get(key)
        if isinstance(finding, dict):
            lines.append(f"{key}={finding.get('grade')}")
    consequence = None
    if isinstance(item.get("result"), dict):
        consequence = item["result"].get("consequence")
    lines.append(f"consequence={consequence or (result or {}).get('consequence')}")
    lines.append(f"This is a sealed {label} replay, not live MC or CoS judgment.")
    if item.get("due_at"):
        lines.insert(4, f"due_at={item.get('due_at')}")
    if item.get("error"):
        lines.append(f"error={item['error']}")
    return "\n".join(str(line) for line in lines)


def _wave2(state, msg, partner):
    op = msg["op"]
    rid = msg["request_id"]
    spec = WAVE2[op[:5]]
    label = spec["label"]
    if op.endswith("_submit"):
        body = {
            "request_id": rid,
            "scenario": spec["scenario"],
            "edition": spec["edition"],
            "fixture_id": msg["fixture_id"],
            "origin": msg["origin"],
            "reason": f"{partner} {msg['origin']} {label}",
            "due_at": msg.get("due_at"),
        }
        admitted = send_message(state, {"op": "submit", "request": body})
        if not isinstance(admitted, dict) or admitted.get("ok") is not True:
            return {"ok": False, "request_id": rid, "status": "blocked", "summary": f"{label} was not admitted."}
        item = admitted.get("item") or {}
        send_message(state, {"op": "wake"})
        return {"ok": True, "request_id": rid, "status": item.get("status") or "queued", "receipt_id": item.get("receipt_id")}
    loaded = send_message(state, {"op": "status" if op.endswith("_status") else "result", "request_id": rid})
    if not isinstance(loaded, dict) or loaded.get("ok") is not True:
        return {"ok": False, "request_id": rid, "status": "blocked", "summary": f"{label} receipt was not found."}
    item = loaded.get("item") or {}
    reply = {"ok": True, "request_id": rid, "status": item.get("status"), "receipt_id": item.get("receipt_id")}
    if op.endswith("_result"):
        reply["summary"] = _wave2_summary(item, loaded.get("result") or item.get("result"), label)
    return reply


def _submit_ok(msg, fixtures):
    return (
        msg.get("fixture_id") in fixtures
        and msg.get("origin") in ("ad_hoc", "plan")
        and (msg.get("due_at") is None or DUE.fullmatch(str(msg.get("due_at"))))
        and (msg.get("due_at") is None or msg.get("origin") == "plan")
    )


class _Intake(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            line = self.rfile.readline(1025)
            if len(line) > 1024 or not line.endswith(b"\n"):
                return
            msg = json.loads(line)
            if not isinstance(msg, dict) or not isinstance(msg.get("request_id"), str) or not REQUEST.fullmatch(msg["request_id"]):
                return
            op = msg.get("op")
            if op in SA39_OPS and set(msg) == {"op", "request_id"}:
                result = send_message(self.server.state, dict(msg, origin=self.server.origin, scenario="SA39-D1"))
            elif op in LIVE_OPS and set(msg) == {"op", "request_id"}:
                result = send_message(self.server.state, dict(msg, origin=self.server.origin, scenario="SA39-LIVE"))
            elif op == "sa001_submit" and set(msg) <= {"op", "request_id", "fixture_id", "origin", "due_at", "partner"}:
                if not _submit_ok(msg, SA001_FIXTURES):
                    return
                result = _sa001(self.server.state, msg, self.server.origin)
            elif op in ("sa001_status", "sa001_result") and set(msg) == {"op", "request_id"}:
                result = _sa001(self.server.state, msg, self.server.origin)
            elif op in REPLAY_SUBMIT and set(msg) <= {"op", "request_id", "fixture_id", "origin", "due_at", "partner"}:
                fixtures = WAVE2[op[:5]]["fixtures"]
                if not _submit_ok(msg, fixtures):
                    return
                result = _wave2(self.server.state, msg, self.server.origin)
            elif op in REPLAY_READ and set(msg) == {"op", "request_id"}:
                result = _wave2(self.server.state, msg, self.server.origin)
            else:
                return
            self.wfile.write(json.dumps(result).encode() + b"\n")
        except (OSError, ValueError):
            return


def serve(worker, paths, ready=None):
    """Start restricted listeners only after the private worker owns its lock."""
    thread = threading.Thread(target=worker.serve, daemon=True)
    thread.start()
    if not worker.wait_listening(5):
        raise RuntimeError("assurance worker unavailable")
    try:
        with ExitStack() as stack:
            for role, path in paths.items():
                path = Path(path)
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.is_socket():
                    path.unlink()
                stack.callback(path.unlink, missing_ok=True)
                server = stack.enter_context(socketserver.UnixStreamServer(str(path), _Intake))
                server.origin = role
                server.state = worker.state_dir
                threading.Thread(target=server.serve_forever, daemon=True).start()
                stack.callback(server.shutdown)
            if ready:
                ready.set()
            thread.join()
    finally:
        if thread.is_alive():
            send_message(worker.state_dir, {"op": "shutdown"})
            thread.join(5)


def library_dir(state):
    configured = os.getenv("MINIMOI_ASSURANCE_LIBRARY")
    if configured:
        return Path(configured)
    packaged = Path("/app/library")
    if packaged.is_dir():
        return packaged
    return Path(state) / "empty"


def main():
    """Start the standing worker on the matching staging or production host."""
    from core.assurance_host import host_kind
    from .dev_transport import Trial
    from .live_standing import LiveStanding
    from .live_transport import LiveTrial
    kind = host_kind()
    if kind not in ("staging", "production"):
        raise RuntimeError("assurance host disabled")
    if not os.getenv("MINIMOI_GATEWAY_KEY_ASSURANCE_JUDGE"):
        raise RuntimeError("missing dedicated credentials")
    if kind == "staging" and not Path("/run/uat_token").is_file():
        raise RuntimeError("missing dedicated credentials")
    if kind == "production" and not Path("/run/assurance_token").is_file():
        raise RuntimeError("missing dedicated credentials")
    if kind == "production" and (Path("/run/uat_token").is_file() or Path("/run/assurance_owner").is_file()):
        raise RuntimeError("production refuses the staging test identity and any owner identity file")
    os.umask(0o077)
    state = Path("/var/lib/assurance")
    lane = Standing(state, Trial, GatewayJudge())
    live = LiveStanding(state, LiveTrial, GatewayJudge())
    worker = Worker(state, library_dir(state), standing=lane, live=live)

    def stop(*_):
        send_message(state, {"op": "shutdown"})

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    serve(worker, {role: f"/run/sa-{role.lower()}/owner.sock" for role in ("MC", "CoS")})


if __name__ == "__main__":
    main()
