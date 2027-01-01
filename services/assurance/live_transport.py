"""Staging transport for the live partner-judgment proof. Not a sealed replay."""
import json
import re
import time
import uuid
from pathlib import Path

from .dev_transport import COS, MC, Transport, uid
from .live import PROMPTS

ALLOWED = frozenset(PROMPTS.values())
_TRANSIENT_HTTP = ("HTTP 502", "HTTP 503", "HTTP 504")


def _transient_gateway(exc):
    text = str(exc)
    return any(code in text for code in _TRANSIENT_HTTP)


class LiveTrial(Transport):
    """Send only the frozen live prompts. A later resume or briefing may open a new chat."""

    def __init__(self, folder):
        super().__init__()
        self.folder = Path(folder)
        self.seen = {}

    def ask(self, role, prompt, conversation_id, record=None):
        if role not in ("MC", "CoS") or prompt not in ALLOWED:
            raise ValueError("wrong live step")
        sent = prompt
        if record is not None:
            if prompt != PROMPTS["design_cos_resume"] or not isinstance(record, dict):
                raise ValueError("record only on resume")
            owner = record.get("owner_choice")
            reply = record.get("mc_reply")
            if owner != PROMPTS["design_mc_choice"] or not isinstance(reply, str) or not reply.strip():
                raise ValueError("record is not the saved design choice")
            sent = (
                prompt
                + "\n\nEarlier design record from this run, conversation "
                + str(record.get("conversation_id"))
                + ", turn "
                + str(record.get("turn_id"))
                + ":\n"
                + owner
                + "\n"
                + reply
            )
        raw = self._send_verified(role, sent, conversation_id, prompt)
        return self.read(role, raw["conversation_id"], raw["turn_id"])

    def _send_verified(self, role, prompt, conversation_id, expected_prompt=None):
        first = conversation_id is None
        mc = role == "MC"
        start = time.monotonic()
        key = "uat" + uid()[:24]
        if first:
            if mc:
                conv = self.call(MC, "/conversations", {"idempotency_key": key, "record_mode": "on_record"})["conversation"]
                cid = conv["id"]
                if not re.fullmatch(r"c-[0-9a-f]{12}", cid):
                    raise ValueError("bad MC id")
            else:
                title = ("uat-" + key + " SA39-LIVE") if self.kind == "staging" else ("SA39-LIVE " + key)
                conv = self.call(COS, "/history/conversations", {"title": title})
                cid = conv["conversation_id"]
                marked = conv.get("uat") is True
                if self.kind == "staging" and not marked:
                    raise ValueError("CoS not marked")
                if self.kind == "production" and marked:
                    raise ValueError("production refuses a marked trial chat")
                if not re.fullmatch(r"cosc-[0-9a-f]{12,32}", cid):
                    raise ValueError("CoS not marked")
        else:
            cid = conversation_id
        request = str(uuid.uuid4())
        (self.folder / ("send-" + key + ".json")).write_text(json.dumps(dict(role=role, cid=cid, key=key, request=request, first=first)))
        if mc:
            base = dict(record_mode="on_record", conversation_id=cid)
            saved = self.call(MC, "/notes", dict(base, request_id=key, text=prompt))["note"]
            if saved["text"] != prompt:
                raise ValueError("note mismatch")
            body = self.call(MC, "/mc/turns", dict(base, note_request_id=saved["request_id"], request_id=request.replace("-", "")))
            if body.get("status") != "answered":
                raise ValueError("MC " + str(body.get("status")))
            note = body["reply_note"]
            tid = body["turn_id"]
            reply = note["text"]
            ref = note["id"]
        else:
            body = self.call(COS, "/send", dict(text=prompt, channel="html_text", conversation_id=cid, device=self.device,
                                                request_id=request, attachments=[], background=True))
            handle = body.get("turn")
            if handle:
                if not re.fullmatch(r"[a-zA-Z0-9_-]+", handle):
                    raise ValueError("bad handle")
                while time.monotonic() - start < 210:
                    try:
                        body = self.call(COS, "/turn/" + handle)
                    except RuntimeError as exc:
                        if _transient_gateway(exc):
                            time.sleep(2)
                            continue
                        raise
                    if body.get("state") == "done":
                        break
                    if body.get("state") == "unknown":
                        raise ValueError("lost turn")
                    time.sleep(2)
                else:
                    raise TimeoutError("CoS")
            saved = []
            history_deadline = time.monotonic() + 45
            while time.monotonic() < history_deadline:
                try:
                    records = self.call(COS, "/history/conversations/" + cid + "/turns")["items"]
                except RuntimeError as exc:
                    if _transient_gateway(exc):
                        time.sleep(2)
                        continue
                    raise
                saved = [x for x in records if x.get("conversation_id") == cid and x.get("status") in ("answered", "recovered")
                         and any(y.get("request_id") == request and y.get("text") == prompt for y in x.get("lines") or [])]
                if saved:
                    break
                time.sleep(1)
            if len(saved) != 1:
                raise ValueError("CoS history identity")
            tid = saved[0]["turn_id"]
            ref = tid
            reply = saved[0]["reply_text"]
            if body.get("reply") and body["reply"] != reply:
                raise ValueError("CoS receipt mismatch")
        self.seen[tid] = (role, cid, ref, reply, prompt, start)
        return dict(conversation_id=cid, turn_id=tid, reply=reply)

    def read(self, role, cid, tid):
        stored_role, stored_cid, ref, reply, prompt, start = self.seen[tid]
        if (role, cid) != (stored_role, stored_cid):
            raise ValueError("wrong observation")
        if role == "MC":
            rows = self._read_get(MC, "/notes?limit=50&conversation=" + cid)["notes"]
            matches = [x for x in rows if x.get("author_kind") == "agent" and x.get("id") == ref and x.get("text") == reply]
            if not any(x.get("text") == prompt for x in rows):
                raise ValueError("missing prompt")
        else:
            rows = self._read_get(COS, "/history/conversations/" + cid + "/turns")["items"]
            matches = [x for x in rows if x.get("turn_id") == tid and x.get("reply_text") == reply
                       and (x.get("user_text") == prompt or any(y.get("text") == prompt for y in x.get("lines") or [])
                            or (isinstance(x.get("user_text"), str) and x.get("user_text").startswith(PROMPTS["design_cos_resume"])))]
        if len(matches) != 1:
            raise ValueError("reply readback failed " + role)
        return dict(conversation_id=cid, turn_id=tid, reply=reply, marked=True, persisted=True,
                    seconds=round(time.monotonic() - start, 2))

    def _read_get(self, service, path):
        deadline = time.monotonic() + 45
        while True:
            try:
                return self.call(service, path)
            except RuntimeError as exc:
                if not _transient_gateway(exc) or time.monotonic() >= deadline:
                    raise
                time.sleep(2)
