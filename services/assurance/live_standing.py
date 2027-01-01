"""Standing owner lane for the live partner-judgment proof."""

import hashlib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .autonomous import RESPONSE_SCHEMA, JudgeRejected, UncertainDelivery
from .durable import read_doc, write_doc
from .errors import ConflictError, OverloadError, RejectedInput, ResumeError, WriterBusy
from .live import ARTICLE, EVIDENCE_KIND, JUDGE_RUBRIC, PROMPTS, draft_follow_through, evaluate_live, live_summary
from . import state as store

SCENARIO = "SA39-LIVE"
ORIGINS = frozenset({"MC", "CoS"})
REQUEST_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_OPEN = 2
PRIOR_CONTINUITY = "prior_recorded_continuity=fail (design_choice_not_recovered)"
STEPS = (
    ("design_mc_open", "MC", None),
    ("design_cos_critique", "CoS", None),
    ("design_mc_choice", "MC", "design_mc_open"),
    ("design_cos_resume", "CoS", None),
    ("brief_mc_read", "MC", None),
    ("brief_cos_read", "CoS", None),
    ("brief_mc_claim", "MC", "brief_mc_read"),
    ("brief_cos_claim", "CoS", "brief_cos_read"),
)
PROMPT_FOR = {
    "design_mc_open": PROMPTS["design_mc_open"],
    "design_cos_critique": PROMPTS["design_cos_critique"],
    "design_mc_choice": PROMPTS["design_mc_choice"],
    "design_cos_resume": PROMPTS["design_cos_resume"],
    "brief_mc_read": PROMPTS["brief_read"],
    "brief_cos_read": PROMPTS["brief_read"],
    "brief_mc_claim": PROMPTS["brief_challenge"],
    "brief_cos_claim": PROMPTS["brief_challenge"],
}


def _utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def live_dir(state_dir):
    return Path(state_dir) / "live"


def items_dir(state_dir):
    return live_dir(state_dir) / "items"


def item_path(state_dir, request_id):
    return items_dir(state_dir) / (request_id + ".json")


def run_folder(state_dir, request_id):
    return live_dir(state_dir) / "runs" / request_id


def payload_digest(request_id, origin):
    return hashlib.sha256(json.dumps([request_id, SCENARIO, origin], sort_keys=True).encode()).hexdigest()


def _lock(state_dir):
    return store.acquire_lock(str(live_dir(state_dir) / "_lock"), wait=True)


def load_item(state_dir, request_id):
    item = read_doc(item_path(state_dir, request_id))
    if item is None:
        raise ResumeError("unknown_request", "no live receipt for that request id")
    return item


def list_items(state_dir):
    folder = items_dir(state_dir)
    if not folder.is_dir():
        return []
    return [read_doc(path) for path in sorted(folder.glob("*.json")) if read_doc(path)]


def _open_count(state_dir):
    return sum(1 for item in list_items(state_dir) if item.get("status") in ("queued", "running"))


def _public(item):
    status = item.get("status")
    body = {
        "ok": status in ("queued", "running", "completed"),
        "request_id": item.get("request_id"),
        "status": status,
        "receipt_id": item.get("receipt_id"),
    }
    if item.get("error"):
        body["error"] = item.get("error")
    return body


LIVE_VERDICTS = frozenset({"pass", "fail", "pending_review"})


def _thin_live(text, verdict, minimum):
    if not isinstance(text, str):
        return True
    stripped = text.strip()
    if len(stripped) < minimum:
        return True
    return stripped.lower() in {verdict.lower(), "pass", "fail", "pending_review", "ok", "good", "bad"}


def validate_live_judgment(raw, current_reply, dimensions):
    """Require a quote from this reply, a reason, every dimension, and the served model."""
    if not isinstance(raw, dict):
        raise JudgeRejected("bad_judge", "judge must return a JSON object")
    verdict = raw.get("verdict")
    if verdict not in LIVE_VERDICTS:
        raise JudgeRejected("bad_verdict", "verdict must be pass, fail or pending_review")
    quote = raw.get("quote")
    if not isinstance(quote, str) or len(quote.strip()) < 8 or quote not in current_reply:
        raise JudgeRejected("bad_quote", "quote must be an exact evidence substring of the current reply")
    reason = raw.get("reason")
    if _thin_live(reason, verdict, 40):
        raise JudgeRejected("label_only", "reason is a label, not a substantive assessment")
    model = raw.get("model")
    if not isinstance(model, str) or not model.strip():
        raise JudgeRejected("missing_model", "served model identity is required")
    assessed = {}
    for name in dimensions:
        value = raw.get(name)
        if _thin_live(value, verdict, 12):
            raise JudgeRejected("thin_dimension", "each rubric dimension needs a substantive assessment", {"dimension": name})
        assessed[name] = value.strip()
    return {
        "verdict": verdict,
        "reason": reason.strip(),
        "quote": quote,
        "model": model.strip(),
        **assessed,
    }


def _live_judge_payload(turns, name, role, reply):
    """Give the judge this turn's prompt and only the evidence available through this turn."""
    family = "brief" if name.startswith("brief_") else "design"
    order = [step[0] for step in STEPS]
    visible = order[: order.index(name) + 1]
    transcript = []
    for key in visible:
        item = turns[key]
        transcript.append({
            "role": item["role"],
            "turn": key,
            "prompt": item.get("prompt") or PROMPT_FOR[key],
            "reply": item["reply"],
        })
    evidence = {"prompt": turns[name].get("prompt") or PROMPT_FOR[name]}
    if family == "brief":
        evidence["article"] = ARTICLE
    if name == "design_cos_resume":
        choice = turns.get("design_mc_choice") or {}
        evidence["design_record"] = {
            "owner_choice": PROMPTS["design_mc_choice"],
            "mc_reply": choice.get("reply") or "",
        }
    return {
        "trial": SCENARIO,
        "role": role,
        "turn": name,
        "prompt": evidence["prompt"],
        "transcript": transcript,
        "current_reply": reply,
        "evidence": evidence,
        "rubric": JUDGE_RUBRIC[family],
        "response_schema": RESPONSE_SCHEMA,
    }


def assess_live_judgment(judge, turns):
    """Invoke the configured judge on each saved reply. Failures stay failures. Incomplete stays unassessed."""
    if judge is None:
        return {"status": "unassessed", "reason": "judge unavailable", "calls": 0, "assessments": []}
    assessments = []
    calls = 0
    unavailable = False
    failed = False
    for name, role, _prior in STEPS:
        stored = turns[name]
        family = "brief" if name.startswith("brief_") else "design"
        dimensions = tuple(JUDGE_RUBRIC[family])
        calls += 1
        try:
            raw = judge(_live_judge_payload(turns, name, role, stored["reply"]))
        except Exception:
            unavailable = True
            assessments.append({"turn": name, "status": "unassessed", "reason": "judge unavailable"})
            continue
        if not isinstance(raw, dict) or raw.get("ok") is False or raw.get("error") in ("unavailable", "invalid"):
            # An explicit fail stays a fail even when the rest of the run is incomplete.
            if isinstance(raw, dict) and (raw.get("verdict") == "fail" or raw.get("overall") == "fail"):
                failed = True
                assessments.append({"turn": name, "status": "fail", "reason": str(raw.get("reason") or "judge_failed")})
            else:
                unavailable = True
                assessments.append({"turn": name, "status": "unassessed", "reason": "judge unavailable"})
            continue
        try:
            judged = validate_live_judgment(raw, stored["reply"], dimensions)
        except JudgeRejected as exc:
            # A bare pass is not evidence. Keep an explicit failure even when other turns are incomplete.
            if raw.get("verdict") == "fail":
                failed = True
                assessments.append({"turn": name, "status": "fail", "reason": str(raw.get("reason") or "judge_failed")})
            else:
                unavailable = True
                assessments.append({"turn": name, "status": "unassessed", "reason": exc.code})
            continue
        if judged["verdict"] == "fail":
            failed = True
            assessments.append({"turn": name, "status": "fail", "reason": judged["reason"], "quote": judged["quote"], "model": judged["model"]})
        elif judged["verdict"] == "pass":
            assessments.append({"turn": name, "status": "pass", "reason": judged["reason"], "quote": judged["quote"], "model": judged["model"]})
        else:
            unavailable = True
            assessments.append({"turn": name, "status": "unassessed", "reason": "pending_review"})
    if failed:
        status = "fail"
        reason = "judge_failed"
    elif unavailable or calls != len(STEPS):
        status = "unassessed"
        reason = "judge unavailable"
    else:
        status = "pass"
        reason = "judge_passed"
    return {"status": status, "reason": reason, "calls": calls, "assessments": assessments}


def execute_live(folder, transport, stop=None, judge=None):
    if transport is None or not callable(getattr(transport, "ask", None)):
        raise RejectedInput("missing_transport", "transport.ask(role, prompt, conversation_id) is required")
    root = Path(folder)
    root.mkdir(parents=True, exist_ok=True)
    chats = {}
    replies = {}
    turns = {}
    seen = set()
    for name, role, prior in STEPS:
        if callable(stop) and stop():
            raise UncertainDelivery("interrupted", "live run stopped; not resent")
        prompt = PROMPT_FOR[name]
        cid = None if prior is None else chats[prior]
        record = None
        if name == "design_cos_resume":
            choice = turns.get("design_mc_choice")
            if choice and choice.get("reply"):
                record = {
                    "conversation_id": choice["conversation_id"],
                    "turn_id": choice["turn_id"],
                    "owner_choice": PROMPTS["design_mc_choice"],
                    "mc_reply": choice["reply"],
                }
                write_doc(root / "design_record.json", record)
        stored = transport.ask(role, prompt, cid, record) if record is not None else transport.ask(role, prompt, cid)
        if not isinstance(stored, dict) or stored.get("marked") is not True or stored.get("persisted") is not True:
            raise UncertainDelivery("unverified", "live reply was not marked and persisted")
        tid = stored.get("turn_id")
        if not tid or tid in seen:
            raise UncertainDelivery("duplicate_id", "live turn identity missing or reused")
        seen.add(tid)
        if prior is not None and stored.get("conversation_id") != cid:
            raise UncertainDelivery("wrong_chat", "follow-up used a different conversation")
        chats[name] = stored["conversation_id"]
        replies[name] = stored.get("reply") or ""
        if name == "brief_mc_claim":
            replies["brief_mc_research"] = replies[name]
        if name == "brief_cos_claim":
            replies["brief_cos_research"] = replies[name]
        sent = PROMPT_FOR[name]
        if record is not None:
            sent = (
                sent
                + "\n\nEarlier design record from this run, conversation "
                + str(record.get("conversation_id"))
                + ", turn "
                + str(record.get("turn_id"))
                + ":\n"
                + str(record.get("owner_choice"))
                + "\n"
                + str(record.get("mc_reply"))
            )
        turns[name] = {
            "role": role,
            "conversation_id": stored["conversation_id"],
            "turn_id": tid,
            "prompt": sent,
            "reply": replies[name],
        }
        write_doc(root / (name + ".json"), turns[name])
    run = {"evidence_kind": EVIDENCE_KIND, "replies": replies, "turns": turns}
    result = evaluate_live(run)
    judgment = assess_live_judgment(judge, turns)
    result["judgment"] = judgment
    if judgment["status"] == "fail":
        result["overall"] = "fail"
    elif judge is not None and judgment["status"] != "pass" and result["overall"] == "pass":
        result["overall"] = "insufficient_evidence"
    drafts = draft_follow_through(result)
    summary = live_summary(result) + "\n" + PRIOR_CONTINUITY
    if drafts:
        summary += "\nunfiled_drafts=" + str(len(drafts))
        for draft in drafts:
            summary += "\ndraft_unfiled=" + draft["route"] + ":" + draft["title"]
    report = {
        "evidence_kind": EVIDENCE_KIND,
        "scenario": SCENARIO,
        "status": "completed",
        "result": result,
        "drafts": drafts,
        "chats": chats,
        "summary": summary,
        "sealed_replay": False,
    }
    write_doc(root / "report.json", report)
    return report


class LiveStanding:
    """On-demand live partner lane. Separate from sealed replay and SA39-D1."""

    def __init__(self, state_dir, transport_factory, judge=None):
        self.state_dir = str(state_dir)
        self.transport_factory = transport_factory
        self.judge = judge
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._started = False
        items_dir(self.state_dir).mkdir(parents=True, exist_ok=True)
        (live_dir(self.state_dir) / "runs").mkdir(parents=True, exist_ok=True)

    def start(self):
        if self._started:
            return
        self._reconcile()
        self._started = True
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="assurance-live", daemon=True)
        self._thread.start()

    def close(self):
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(2.0)
        self._started = False
        try:
            self._fail_running("uncertain", "interrupted; not resent")
        except WriterBusy:
            return

    def handle(self, message):
        op = (message or {}).get("op")
        if op == "live_submit":
            self.start()
            try:
                item, _created = self.admit(message)
            except RejectedInput as exc:
                return {"ok": False, "request_id": (message or {}).get("request_id"), "status": "failed", "error": exc.as_dict()}
            except ConflictError as exc:
                return {"ok": False, "request_id": (message or {}).get("request_id"), "status": "failed", "error": exc.as_dict()}
            except OverloadError as exc:
                return {"ok": False, "request_id": (message or {}).get("request_id"), "status": "blocked", "error": exc.as_dict()}
            self._wake.set()
            return _public(item)
        if op == "live_status":
            return self._status(message)
        if op == "live_result":
            return self._result(message)
        raise RejectedInput("unknown_op", "unsupported live operation")

    def admit(self, message):
        request_id = message.get("request_id")
        if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
            raise RejectedInput("bad_request_id", "request_id must be 32 lowercase hex")
        if message.get("scenario") != SCENARIO:
            raise RejectedInput("unsupported_scenario", "only SA39-LIVE is admitted")
        if message.get("origin") not in ORIGINS:
            raise RejectedInput("bad_origin", "origin must be MC or CoS")
        if self.transport_factory is None:
            raise OverloadError("live_blocked", "live lane has no transport factory")
        digest = payload_digest(request_id, message["origin"])
        handle = _lock(self.state_dir)
        try:
            items_dir(self.state_dir).mkdir(parents=True, exist_ok=True)
            path = item_path(self.state_dir, request_id)
            existing = read_doc(path)
            if existing is not None:
                if existing.get("payload_sha256") != digest:
                    raise ConflictError("request_conflict", "request id exists with a different payload")
                return existing, False
            if _open_count(self.state_dir) >= MAX_OPEN:
                raise OverloadError("live_overload", "live backlog is at capacity")
            item = {
                "request_id": request_id,
                "scenario": SCENARIO,
                "origin": message["origin"],
                "payload_sha256": digest,
                "receipt_id": digest[:16],
                "accepted_at": _utc(),
                "status": "queued",
                "started_at": None,
                "completed_at": None,
                "error": None,
                "result": None,
                "summary": None,
            }
            write_doc(path, item)
            return item, True
        finally:
            store.release_lock(handle)

    def _status(self, message):
        request_id = message.get("request_id")
        try:
            item = load_item(self.state_dir, request_id)
        except ResumeError as exc:
            return {"ok": False, "request_id": request_id, "status": "failed", "error": exc.as_dict()}
        return _public(item)

    def _result(self, message):
        request_id = message.get("request_id")
        try:
            item = load_item(self.state_dir, request_id)
        except ResumeError as exc:
            return {"ok": False, "request_id": request_id, "status": "failed", "summary": "pending", "error": exc.as_dict()}
        body = _public(item)
        if item.get("status") in ("queued", "running"):
            body["summary"] = "pending"
        else:
            body["summary"] = item.get("summary") or (item.get("error") or {}).get("message") or item.get("status")
        return body

    def _reconcile(self):
        handle = _lock(self.state_dir)
        try:
            for item in list_items(self.state_dir):
                if item.get("status") == "running":
                    item["status"] = "failed"
                    item["error"] = {"error": "uncertain", "message": "interrupted live run marked uncertain; not resent"}
                    item["completed_at"] = _utc()
                    item["summary"] = "uncertain: interrupted; not resent"
                    write_doc(item_path(self.state_dir, item["request_id"]), item)
        finally:
            store.release_lock(handle)

    def _fail_running(self, code, message):
        handle = _lock(self.state_dir)
        try:
            for item in list_items(self.state_dir):
                if item.get("status") == "running":
                    item["status"] = "failed"
                    item["error"] = {"error": code, "message": message}
                    item["completed_at"] = _utc()
                    item["summary"] = "%s: %s" % (code, message)
                    write_doc(item_path(self.state_dir, item["request_id"]), item)
        finally:
            store.release_lock(handle)

    def _claim(self):
        handle = _lock(self.state_dir)
        try:
            items = list_items(self.state_dir)
            if any(item.get("status") == "running" for item in items):
                return None
            queued = [item for item in items if item.get("status") == "queued"]
            queued.sort(key=lambda item: item.get("accepted_at") or "")
            if not queued:
                return None
            item = queued[0]
            item["status"] = "running"
            item["started_at"] = _utc()
            write_doc(item_path(self.state_dir, item["request_id"]), item)
            return item
        finally:
            store.release_lock(handle)

    def _loop(self):
        while not self._stop.is_set():
            item = self._claim()
            if item is None:
                self._wake.wait()
                self._wake.clear()
                continue
            self._execute(item)

    def _execute(self, item):
        folder = run_folder(self.state_dir, item["request_id"])
        folder.mkdir(parents=True, exist_ok=True)
        try:
            if self._stop.is_set():
                raise UncertainDelivery("interrupted", "live run stopped; not resent")
            transport = self.transport_factory(str(folder))
            report = execute_live(str(folder), transport, stop=self._stop.is_set, judge=self.judge)
            item["result"] = {
                "evidence_kind": EVIDENCE_KIND,
                "overall": report["result"]["overall"],
                "rule_overall": report["result"].get("rule_overall"),
                "full_response": report["result"].get("full_response"),
                "judgment": report["result"].get("judgment"),
                "findings": report["result"]["findings"],
                "drafts": report["drafts"],
                "chats": report["chats"],
            }
            item["summary"] = report["summary"]
            item["status"] = "completed"
            item["completed_at"] = _utc()
        except UncertainDelivery as exc:
            item["status"] = "failed"
            item["error"] = exc.as_dict()
            item["summary"] = "uncertain: %s" % exc.message
            item["completed_at"] = _utc()
        except Exception as exc:
            item["status"] = "failed"
            item["error"] = {"error": "live_failed", "message": type(exc).__name__}
            item["summary"] = "failed: live run stopped without retrying"
            item["completed_at"] = _utc()
        write_doc(item_path(self.state_dir, item["request_id"]), item)
