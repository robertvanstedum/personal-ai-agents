"""Single-owner staging lab. The socket is private to Guild and this process."""
import contextlib
import hashlib
import json
import os
import socketserver
import traceback
from pathlib import Path

from ms import common, infra, ledger, runner, trailpage
from ms.session import Session

SOCKET = Path("/lab/machine.sock")
SCENARIOS = {"s14_fleeting", "s15_chattering", "s16_standing_acknowledged",
             "s17_return_after_claim", "s18_summary_survives_clear", "s18_summary_counts",
             "s12_full_trail", "s5_duplicate", "s3_repeats"}
ACTORS = {"Dana", "Lee", "Ruiz"}
ADVANCE = {"minute": "1m", "five": "5m", "ten": "10m", "thirty": "30m"}


def state():
    with common.connect() as c:
        meta = infra.run_info(c)
        if meta["scenario"] == "t01_latency":
            return {"version": meta["run_id"], "clock": "—", "cases": [], "provider": [],
                    "work_orders": [], "trail": [], "timers": [], "limits": [], "scenario": "benchmark"}
        data = ledger.build(c)
        fleet = common.load_fleet()
        trail = c.execute("SELECT * FROM trail ORDER BY seq DESC LIMIT 600").fetchall()
        data["trail"] = [dict(at=common.tstr(r["at"], fleet), case=r["case_id"],
                              label=trailpage.LABEL.get(r["kind"], r["kind"]),
                              detail=trailpage.describe(r, fleet)) for r in trail]
        data["profile"] = meta["policy"]["policy_profile"]
        data["version"] = hashlib.sha256((meta["run_id"] + json.dumps(data, sort_keys=True)).encode()).hexdigest()
        return data


def perform(req):
    before = state()
    action = req.get("action")
    if action == "status":
        return before
    if req.get("version") != before["version"]:
        return dict(before, notice="This run changed. Review the updated case before trying again.")
    message = ""
    if action == "start":
        infra.reset_run("guild", 17, common.at_local("2026-12-18", "14:00"), profile="realistic")
        with contextlib.closing(Session()) as s:
            s.emit("M-17", [(110, 0)], at="14:02")
    elif action in SCENARIOS:
        *_, diffs = runner.run_scenario(action)
        message = ("The run matched its expected ledger." if not diffs else
                   "The run differed from its expected ledger. Review the trail.")
    else:
        if before["scenario"] != "guild":
            raise ValueError("Start a guided case before using the controls.")
        case = before["cases"][-1]
        if len(before["cases"]) >= 12 or len(before["trail"]) >= 550:
            raise ValueError("Run limit reached. Start a new guided case.")
        with contextlib.closing(Session()) as s:
            if action in ADVANCE:
                s.advance(by=ADVANCE[action])
            elif action in ("clear", "raise", "repeat"):
                s.advance(by="1m")
                s.emit("M-17", [] if action == "clear" else [(110, 0)])
            elif action == "ack" and req.get("actor") in ACTORS:
                result = s.acknowledge(case["case"], req["actor"])
                message = (f"{req['actor']} acknowledged case {case['case']}." if result["result"] == "done"
                           else "Acknowledgement refused. " + result["reason"])
            elif action == "complete":
                orders = [w for w in before["work_orders"] if w["status"] == "Open"]
                if not orders:
                    raise ValueError("There is no open work order.")
                s.complete_work_order(orders[0]["id"], "Nolan", "Simulated inspection completed")
            else:
                raise ValueError("Choose a listed lab action.")
    return dict(state(), notice=message)


class Request(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(12)
        try:
            result = perform(json.loads(self.rfile.readline(2048)))
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            traceback.print_exc()
            result = {"error": "Lab unavailable. Refresh to check the current state."}
        self.wfile.write(json.dumps(result).encode() + b"\n")


if __name__ == "__main__":
    os.umask(0o077)
    if SOCKET.is_socket():
        SOCKET.unlink()
    with socketserver.UnixStreamServer(str(SOCKET), Request) as server:
        server.serve_forever()
