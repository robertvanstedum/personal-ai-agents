"""Explicit owner chat commands for Service Assurance on staging (INIT-0039).

Only a kept turn supplies identity. Neither quoted scenario text nor a model reply
can choose a target, route, prompt or credential. Each host has its own socket.
SA39-D1 remains the three-turn live demonstration. SA39-LIVE is the standing live
partner-judgment proof, labeled live_partner. SA-001 is the sealed second-opinion
replay, admitted as ad hoc or plan work through the same worker. SA-002 and SA-004
are sealed wave 2 replays on that same worker. SA-003, SA-005 and SA-006 are
sealed wave 3 replays on that same worker. SA-007 through SA-011 are sealed
wave 4 replays on that same worker.
"""
import hashlib
import json
import os
import re
import socket

_START = re.compile(r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa39-d1(?: scenario)?(?: on dev| in dev)?(?: now)?[.?!]?", re.I)
_READ = re.compile(r"sa39-d1 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_LIVE_START = re.compile(r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa39-live(?: scenario)?(?: on dev| in dev)?(?: now)?[.?!]?", re.I)
_LIVE_READ = re.compile(r"sa39-live (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA001_CHECK = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?check (?:the |my )?second opinion(?: now)?[.?!]?",
    re.I,
)
_SA001_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-001"
    r"(?: scenario)?(?: (c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA001_READ = re.compile(r"sa-001 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA002_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-002"
    r"(?: scenario)?(?: (s2c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA002_READ = re.compile(r"sa-002 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA004_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-004"
    r"(?: scenario)?(?: (s4c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA004_READ = re.compile(r"sa-004 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA003_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-003"
    r"(?: scenario)?(?: (s3c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA003_READ = re.compile(r"sa-003 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA005_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-005"
    r"(?: scenario)?(?: (s5c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA005_READ = re.compile(r"sa-005 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA006_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-006"
    r"(?: scenario)?(?: (s6c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA006_READ = re.compile(r"sa-006 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA007_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-007"
    r"(?: scenario)?(?: (s7c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA007_READ = re.compile(r"sa-007 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA008_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-008"
    r"(?: scenario)?(?: (s8c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA008_READ = re.compile(r"sa-008 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA009_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-009"
    r"(?: scenario)?(?: (s9c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA009_READ = re.compile(r"sa-009 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA010_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-010"
    r"(?: scenario)?(?: (s10c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA010_READ = re.compile(r"sa-010 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
_SA011_START = re.compile(
    r"(?:(?:mc|cos),? )?(?:please |can you |could you )?run (?:the )?(?:assurance )?(?:scenario )?sa-011"
    r"(?: scenario)?(?: (s11c0[1-8]))?( plan)?(?: due ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z))?"
    r"(?: on dev| in dev)?(?: now)?[.?!]?",
    re.I,
)
_SA011_READ = re.compile(r"sa-011 (status|results?) ([a-f0-9]{32})[.?]?", re.I)
OFF = "SA39-D1 is unavailable here. Use the enabled owner chat in dev."
OFF_LIVE = "SA39-LIVE is unavailable here. Use the enabled owner chat in dev."
OFF_SA001 = "SA-001 is unavailable here. Use the enabled owner chat in dev."
OFF_SA002 = "SA-002 is unavailable here. Use the enabled owner chat in dev."
OFF_SA003 = "SA-003 is unavailable here. Use the enabled owner chat in dev."
OFF_SA004 = "SA-004 is unavailable here. Use the enabled owner chat in dev."
OFF_SA005 = "SA-005 is unavailable here. Use the enabled owner chat in dev."
OFF_SA006 = "SA-006 is unavailable here. Use the enabled owner chat in dev."
OFF_SA007 = "SA-007 is unavailable here. Use the enabled owner chat in dev."
OFF_SA008 = "SA-008 is unavailable here. Use the enabled owner chat in dev."
OFF_SA009 = "SA-009 is unavailable here. Use the enabled owner chat in dev."
OFF_SA010 = "SA-010 is unavailable here. Use the enabled owner chat in dev."
OFF_SA011 = "SA-011 is unavailable here. Use the enabled owner chat in dev."
FIXTURES = frozenset({"c01", "c02", "c03", "c04", "c05", "c06", "c07", "c08"})
SA002_FIXTURES = frozenset({f"s2c0{i}" for i in range(1, 9)})
SA003_FIXTURES = frozenset({f"s3c0{i}" for i in range(1, 9)})
SA004_FIXTURES = frozenset({f"s4c0{i}" for i in range(1, 9)})
SA005_FIXTURES = frozenset({f"s5c0{i}" for i in range(1, 9)})
SA006_FIXTURES = frozenset({f"s6c0{i}" for i in range(1, 9)})
SA007_FIXTURES = frozenset({f"s7c0{i}" for i in range(1, 9)})
SA008_FIXTURES = frozenset({f"s8c0{i}" for i in range(1, 9)})
SA009_FIXTURES = frozenset({f"s9c0{i}" for i in range(1, 9)})
SA010_FIXTURES = frozenset({f"s10c0{i}" for i in range(1, 9)})
SA011_FIXTURES = frozenset({f"s11c0{i}" for i in range(1, 9)})
WAVE2 = {
    "sa002": {"label": "SA-002", "fixtures": SA002_FIXTURES, "off": OFF_SA002, "default": "s2c01", "start": _SA002_START, "read": _SA002_READ},
    "sa003": {"label": "SA-003", "fixtures": SA003_FIXTURES, "off": OFF_SA003, "default": "s3c01", "start": _SA003_START, "read": _SA003_READ},
    "sa004": {"label": "SA-004", "fixtures": SA004_FIXTURES, "off": OFF_SA004, "default": "s4c01", "start": _SA004_START, "read": _SA004_READ},
    "sa005": {"label": "SA-005", "fixtures": SA005_FIXTURES, "off": OFF_SA005, "default": "s5c01", "start": _SA005_START, "read": _SA005_READ},
    "sa006": {"label": "SA-006", "fixtures": SA006_FIXTURES, "off": OFF_SA006, "default": "s6c01", "start": _SA006_START, "read": _SA006_READ},
    "sa007": {"label": "SA-007", "fixtures": SA007_FIXTURES, "off": OFF_SA007, "default": "s7c01", "start": _SA007_START, "read": _SA007_READ},
    "sa008": {"label": "SA-008", "fixtures": SA008_FIXTURES, "off": OFF_SA008, "default": "s8c01", "start": _SA008_START, "read": _SA008_READ},
    "sa009": {"label": "SA-009", "fixtures": SA009_FIXTURES, "off": OFF_SA009, "default": "s9c01", "start": _SA009_START, "read": _SA009_READ},
    "sa010": {"label": "SA-010", "fixtures": SA010_FIXTURES, "off": OFF_SA010, "default": "s10c01", "start": _SA010_START, "read": _SA010_READ},
    "sa011": {"label": "SA-011", "fixtures": SA011_FIXTURES, "off": OFF_SA011, "default": "s11c01", "start": _SA011_START, "read": _SA011_READ},
}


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
    if _LIVE_START.fullmatch(line):
        return 'live_submit', None
    m = _LIVE_READ.fullmatch(line)
    if m:
        return ('live_status' if m[1].lower() == 'status' else 'live_result', m[2].lower())
    if _SA001_CHECK.fullmatch(line):
        return 'sa001_submit', {'fixture_id': 'c02', 'origin': 'ad_hoc', 'due_at': None}
    m = _SA001_START.fullmatch(line)
    if m:
        fixture = (m.group(1) or 'c02').lower()
        origin = 'plan' if m.group(2) else 'ad_hoc'
        due_at = m.group(3)
        if due_at and origin != 'plan':
            return None
        return 'sa001_submit', {'fixture_id': fixture, 'origin': origin, 'due_at': due_at}
    m = _SA001_READ.fullmatch(line)
    if m:
        return ('sa001_status' if m[1].lower() == 'status' else 'sa001_result', m[2].lower())
    for prefix, spec in WAVE2.items():
        m = spec["start"].fullmatch(line)
        if m:
            fixture = (m.group(1) or spec["default"]).lower()
            origin = 'plan' if m.group(2) else 'ad_hoc'
            due_at = m.group(3)
            if due_at and origin != 'plan':
                return None
            return prefix + '_submit', {'fixture_id': fixture, 'origin': origin, 'due_at': due_at}
        m = spec["read"].fullmatch(line)
        if m:
            return (prefix + '_status' if m[1].lower() == 'status' else prefix + '_result', m[2].lower())
    return None


def active():
    """Keep the command surface off unless the matching staging or production host is enabled."""
    from core.assurance_host import command_surface_on
    return command_surface_on()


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


def _sa39(origin, principal, cid, turn, text, parsed, path):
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


def _sa001(origin, principal, cid, turn, parsed, path):
    op, payload = parsed
    if op == "sa001_submit":
        fixture = payload["fixture_id"]
        plan = payload["origin"]
        due_at = payload.get("due_at")
        if fixture not in FIXTURES or plan not in ("ad_hoc", "plan"):
            return OFF_SA001
        rid = hashlib.sha256(json.dumps([origin, principal, cid, turn, "SA-001", fixture, plan, due_at]).encode()).hexdigest()[:32]
        request = dict(op=op, request_id=rid, fixture_id=fixture, origin=plan, due_at=due_at, partner=origin)
    else:
        rid = payload
        request = dict(op=op, request_id=rid)
    query = f"SA-001 result {rid}"
    try:
        result = _send(path, request)
        if not isinstance(result, dict) or result.get("request_id") != rid:
            raise ValueError("unconfirmed")
        if result.get("ok") is not True:
            if result.get("status") == "failed":
                return f"SA-001 {rid} failed. The worker stopped without retrying. Review the saved evidence."
            if result.get("status") == "blocked":
                return "SA-001 is blocked. No run was admitted."
            raise ValueError("unconfirmed")
        state = result.get("status")
        if state not in ("queued", "running", "completed", "failed", "blocked"):
            raise ValueError("unknown status")
        detail = result.get("summary")
        if op == "sa001_result" and isinstance(detail, str) and detail.strip():
            return f"SA-001 {rid} · {state}\n{detail[:3500]}"
        return f"SA-001 · {state}. For the assessment, ask this partner\n{query}"
    except (OSError, ValueError, TypeError):
        return f"I could not confirm SA-001. Check before requesting another run.\n{query}"


def _wave2(origin, principal, cid, turn, parsed, path):
    op, payload = parsed
    prefix = op[:5]
    spec = WAVE2[prefix]
    label = spec["label"]
    if op.endswith("_submit"):
        fixture = payload["fixture_id"]
        plan = payload["origin"]
        due_at = payload.get("due_at")
        if fixture not in spec["fixtures"] or plan not in ("ad_hoc", "plan"):
            return spec["off"]
        rid = hashlib.sha256(json.dumps([origin, principal, cid, turn, label, fixture, plan, due_at]).encode()).hexdigest()[:32]
        request = dict(op=op, request_id=rid, fixture_id=fixture, origin=plan, due_at=due_at, partner=origin)
    else:
        rid = payload
        request = dict(op=op, request_id=rid)
    query = f"{label} result {rid}"
    try:
        result = _send(path, request)
        if not isinstance(result, dict) or result.get("request_id") != rid:
            raise ValueError("unconfirmed")
        if result.get("ok") is not True:
            if result.get("status") == "failed":
                return f"{label} {rid} failed. The worker stopped without retrying. Review the saved evidence."
            if result.get("status") == "blocked":
                return f"{label} is blocked. No run was admitted."
            raise ValueError("unconfirmed")
        state = result.get("status")
        if state not in ("queued", "running", "completed", "failed", "blocked"):
            raise ValueError("unknown status")
        detail = result.get("summary")
        if op.endswith("_result") and isinstance(detail, str) and detail.strip():
            return f"{label} {rid} · {state}\n{detail[:3500]}"
        return f"{label} · {state}. For the assessment, ask this partner\n{query}"
    except (OSError, ValueError, TypeError):
        return f"I could not confirm {label}. Check before requesting another run.\n{query}"


def _live(origin, principal, cid, turn, text, parsed, path):
    op, ref = parsed
    rid = ref or hashlib.sha256(json.dumps([origin, principal, cid, turn, "SA39-LIVE"]).encode()).hexdigest()[:32]
    query = f"SA39-LIVE result {rid}"
    try:
        result = _send(path, dict(op=op, request_id=rid))
        if not isinstance(result, dict) or result.get("request_id") != rid:
            raise ValueError("unconfirmed")
        if result.get("ok") is not True:
            if result.get("status") == "failed" and result.get("receipt_id"):
                return f"SA39-LIVE {rid} failed. The worker stopped without retrying. Review the saved evidence."
            if result.get("status") == "blocked":
                return "SA39-LIVE is blocked. No run was admitted."
            raise ValueError("unconfirmed")
        state = result.get("status")
        if state not in ("queued", "running", "completed", "failed", "blocked", "uncertain"):
            raise ValueError("unknown status")
        detail = result.get("summary")
        if op == "live_result" and isinstance(detail, str) and detail.strip():
            return f"SA39-LIVE {rid} · {state}\n{detail[:3500]}"
        return f"SA39-LIVE · {state}. For the assessment, ask this partner\n{query}"
    except (OSError, ValueError, TypeError):
        return f"I could not confirm SA39-LIVE. Check before requesting another run.\n{query}"


def _off_for(parsed):
    if not parsed:
        return OFF
    op = str(parsed[0])
    if op.startswith("live_"):
        return OFF_LIVE
    if op.startswith("sa001"):
        return OFF_SA001
    spec = WAVE2.get(op[:5])
    if spec:
        return spec["off"]
    return OFF


def command(origin, principal, cid, turn, text):
    """Request a bounded job or read its receipt. Refuse missing owner or ambiguous status."""
    parsed = parse(text)
    unavailable = _off_for(parsed)
    if not parsed or not active() or origin not in ("MC","CoS") or not principal or not cid or not turn:
        return unavailable
    path = os.getenv("MINIMOI_ASSURANCE_SOCKET")
    if not path or principal != os.getenv("MINIMOI_ASSURANCE_OWNER"):
        return unavailable
    op = str(parsed[0])
    if op.startswith("live_"):
        return _live(origin, principal, cid, turn, text, parsed, path)
    if op.startswith("sa001"):
        return _sa001(origin, principal, cid, turn, parsed, path)
    if op[:5] in WAVE2:
        return _wave2(origin, principal, cid, turn, parsed, path)
    return _sa39(origin, principal, cid, turn, text, parsed, path)


def cos_reply(history, kept, binding, body):
    """Reconcile the signed owner with the text saved by the real CoS history."""
    parsed = parse((body or {}).get("text"))
    unavailable = _off_for(parsed)
    principal = (binding or {}).get("principal")
    if not principal or binding.get("origin") not in ("owner", "assurance") or body.get("attachments"):
        return unavailable
    cid, tid = kept['conversation_id'], kept['turn_id']
    chat = history.conversation(cid)
    turn = history.turn(cid, tid)
    from core.assurance_host import cos_environment_allowed
    if (not cos_environment_allowed(history.environment) or not chat or chat.get("conversation_id") != cid
            or chat.get("private") or chat.get("read_only") or not turn
            or turn.get("conversation_id") != cid or turn.get("status") != "pending"
            or turn.get("user_text") != body["text"].strip()):
        return unavailable
    return command("CoS", principal, cid, tid, turn["user_text"])
