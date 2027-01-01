"""Explicit owner chat commands for the SA39-D1 dev demonstration (INIT-0039 v1.4).

Only a kept turn supplies identity. Neither quoted scenario text nor a model reply
can choose a target, route, prompt or credential. Each host has its own socket.
"""
import hashlib
import json
import os
import re
import socket

_START = re.compile(r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa39-d1(?: scenario)?(?: on dev| in dev)?(?: now)?[.?!]?", re.I)
_READ = re.compile(r"sa39-d1 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
OFF = "SA39-D1 is unavailable here. Use the enabled owner chat in dev."


def parse(text):
    """Recognize a single explicit request only, with no additional instructions."""
    if not isinstance(text, str) or len(text) > 128 or '\n' in text:
        return None
    line = text.strip()
    if _START.fullmatch(line):
        return 'sa_submit', None
    m = _READ.fullmatch(line)
    if m:
        return ('sa_status' if m[1].lower() == 'status' else 'sa_result', m[2].lower())


def active():
    """Keep the new command surface off unless enabled in the dev deployment."""
    return (os.getenv("MINIMOI_ASSURANCE") == "1" and os.getenv("MINIMOI_ENV") == "staging"
            and os.getenv("MINIMOI_ROLE") == "standby" and os.getenv("BASE_URL") == "https://dev.minimoi.ai")


def _send(path, request):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(2)
        client.connect(path)
        client.sendall(json.dumps(request).encode()+b"\n")
        with client.makefile("rb") as stream:
            raw = stream.readline(16385)
        if len(raw) > 16384 or not raw.endswith(b'\n'):
            raise ValueError("bad receipt")
        return json.loads(raw)


def command(origin, principal, cid, turn, text):
    """Request a bounded job or read its receipt. Refuse missing owner or ambiguous status."""
    parsed = parse(text)
    if not parsed or not active() or origin not in ("MC","CoS") or not principal or not cid or not turn:
        return OFF
    path = os.getenv("MINIMOI_ASSURANCE_SOCKET")
    if not path or principal != os.getenv("MINIMOI_ASSURANCE_OWNER"):
        return OFF
    op, ref = parsed
    # Retrying the same saved turn must always resolve to the original receipt.
    rid = ref or hashlib.sha256(json.dumps([origin, principal, cid, turn, "SA39-D1"]).encode()).hexdigest()[:32]
    query = f"SA39-D1 result {rid}"
    try:
        result = _send(path, dict(op=op, request_id=rid))
        if not isinstance(result, dict) or result.get("request_id") != rid:
            raise ValueError("unconfirmed")
        if result.get("ok") is not True:
            if result.get("status") == "failed" and result.get("receipt_id"):
                return f"SA39-D1 {rid} failed. The worker stopped without retrying. Review the saved evidence."
            if result.get("status") == "blocked":
                return "SA39-D1 is blocked. No run was admitted."
            raise ValueError("unconfirmed")
        state = result.get("status")
        if state not in ("queued", "running", "completed", "failed", "blocked", "uncertain"):
            raise ValueError("unknown status")
        detail = result.get("summary")
        if op == "sa_result" and isinstance(detail, str) and detail.strip():
            return f"SA39-D1 {rid} · {state}\n{detail[:3500]}"
        return f"SA39-D1 · {state}. For the assessment, ask this partner\n{query}"
    except (OSError, ValueError, TypeError):
        return f"I could not confirm SA39-D1. Check before requesting another run.\n{query}"


def cos_reply(history, kept, binding, body):
    """Reconcile the signed owner with the text saved by the real CoS history."""
    principal = (binding or {}).get("principal")
    if not principal or binding.get("origin") != "owner" or body.get("attachments"):
        return OFF
    cid, tid = kept['conversation_id'], kept['turn_id']
    chat = history.conversation(cid)
    turn = history.turn(cid, tid)
    if (history.environment != "dev" or not chat or chat.get("conversation_id") != cid
            or chat.get("private") or chat.get("read_only") or not turn
            or turn.get("conversation_id") != cid or turn.get("status") != "pending"
            or turn.get("user_text") != body["text"].strip()):
        return OFF
    return command("CoS", principal, cid, tid, turn["user_text"])
