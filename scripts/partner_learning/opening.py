"""Verify one retained opening against its exercise. See specs/partner-evidence-p2.md."""
import json
import re

from .history import digest, instant

INSTRUCTION = ("Reply to the owner. This is a text exercise. Do not use tools or take external actions."
               "\n\nOwner\n\n")
ROUTES = {
    "MC": {"human": ("owner", "mc:owner"), "system": ("guild_platform", "mc:platform"),
           "assistant": ("master_craftsman", "mc:agent")},
    "CoS": {"human": ("owner", "cos:user_text"), "assistant": ("cos", "cos:reply_text")},
}


def _timestamp(value):
    """Refuse unsupported precision instead of silently truncating it at the cutoff."""
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
                        r"(?:[.][0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})", value):
        raise ValueError("expected a timestamp to microsecond precision or coarser")
    return instant(value)


def _source_times(source, header, rows, role):
    """Match the on-record export directly, without relying on the shelf's parser."""
    if digest(source) != header["source_sha256"]:
        raise ValueError("export bytes changed")
    doc = json.loads(source)
    if not doc["source_id"] or doc["source_id"] != header["source_id"]:
        raise ValueError("wrong source")
    if role == "MC":
        if (doc["schema"] != "minimoi.mc-conversation/1" or doc.get("legacy") is not False
                or doc.get("scope") is not None or doc["source_id"] != f"{doc['instance']}:{doc['conversation_id']}"):
            raise ValueError("unsupported MC export")
        times = []
        for item, row in zip(doc["turns"][:len(rows)], rows, strict=True):
            if (item["note_id"] != row["attrs"]["seq"] or item["who"] != row["attrs"]["who"]
                    or item.get("voice") is not None or "mc:" + item["author_kind"] != row["basis"]
                    or item["text"] != row["text"]):
                raise ValueError("different MC evidence")
            times.append(item["created_at"])
    else:
        meta = json.loads(doc["conversation"])
        if (doc["schema"] != "minimoi.cos-conversation-export/1"
                or meta["schema"] != "minimoi.cos.conversation/1" or meta["private"] is not False
                or meta.get("uat", False) is not False or meta["data_scope"] != "personal"
                or meta["environment"] != doc["environment"] or meta["conversation_id"] != doc["conversation_id"]
                or doc["source_id"] != f"{doc['environment']}:{doc['conversation_id']}"):
            raise ValueError("unsupported CoS export")
        pending, answered = map(json.loads, doc["turns"].splitlines()[:2])
        if (pending["status"] != "pending" or pending.get("reply_text") is not None
                or answered["status"] != "answered" or answered["reply_text"] != rows[-1]["text"]
                or pending["created_at"] != answered["created_at"] or pending["seq"] != answered["seq"]):
            raise ValueError("expected pending and answered journal entries")
        for item, row in zip((pending, answered), rows, strict=True):
            if (item["conversation_id"] != doc["conversation_id"] or item["turn_id"] != row["attrs"]["turn"]
                    or item["seq"] != row["attrs"]["seq"] or item["user_text"] != rows[0]["text"]):
                raise ValueError("different CoS evidence")
        times = [pending["created_at"], answered["answered_at"]]
    previous = None
    for stamp, row in zip(times, rows, strict=True):
        at = _timestamp(stamp)
        if at.replace(microsecond=0) != _timestamp(row["attrs"]["ts"]) or (previous and at < previous):
            raise ValueError("source timing disagrees")
        previous = at
    return times


def opening(raw, role, reference, sheet, cutoff, *, include_reply=False, source=None):
    """Check a pinned private edition, emitting neither text nor filenames. Never infer model exposure."""
    if not re.fullmatch("[a-f0-9]{64}", reference["source_sha256"] or ""):
        raise ValueError("missing source digest")
    if role not in ROUTES or digest(raw) != reference["edition_sha256"]:
        raise ValueError("wrong role or edition")
    end = reference["reply_row"]
    if type(end) is not int or end < 2:
        raise ValueError("missing first reply")
    lines = raw.splitlines()
    if len(lines) <= end:
        raise ValueError("incomplete opening")
    # Later text never contributes to the view. The whole edition hash pins the evidence.
    header, *rows = [json.loads(line) for line in lines[:end + 1]]
    if (header["format"] != "minimoi-session-turns/1" or header["provider"] != "minimoi-" + role.lower()
            or header["source_sha256"] != reference["source_sha256"] or header["omitted"] != {}
            or header["malformed_lines"] != 0 or header["redacted_turns"] != 0):
        raise ValueError("unsupported or incomplete edition")
    if (reference["opening_rows"] != list(range(1, end))
            or reference["input_hashes"] != [x["sha256"] for x in rows[:-1]]
            or reference["reply_sha256"] != rows[-1]["sha256"]
            or reference["reply_time"] != rows[-1]["attrs"]["ts"]):
        raise ValueError("wrong evidence selection")
    previous = None
    for number, row in enumerate(rows, 1):
        speaker = "human" if number == 1 else "assistant" if number == end else "system"
        attrs = row["attrs"]
        if (row["ordinal"] != number or row["speaker"] != speaker or not row["text"].strip()
                or ROUTES[role].get(speaker) != (attrs["who"], row["basis"])
                or digest(row["text"].encode()) != row["sha256"]):
            raise ValueError("unexpected opening row")
        if role == "MC":
            if type(attrs["seq"]) is not int or attrs["seq"] != rows[0]["attrs"]["seq"] + number - 1:
                raise ValueError("non-contiguous MC record")
        elif not attrs["turn"] or attrs["turn"] != rows[0]["attrs"]["turn"]:
            raise ValueError("different CoS turn")
        at = _timestamp(attrs["ts"])
        if previous and at < previous:
            raise ValueError("inconsistent time")
        previous = at
    expected = INSTRUCTION + rows[0]["text"]
    for row in rows[1:-1]:
        expected += "\n\nPlatform message\n\n" + row["text"]
    if sheet != (expected + "\n").encode():
        raise ValueError("learner input differs from retained opening")
    limit = _timestamp(cutoff)
    if source is None:
        times = [row["attrs"]["ts"] for row in rows]
        scope = "retained transcript only, cutoff second excluded"
    else:
        times = _source_times(source, header, rows, role)
        scope = "matched export timestamps"
    visible = []
    for row, stamp in zip(rows, times, strict=True):
        if row["speaker"] == "assistant" and not include_reply:
            break
        # An edition timestamp is rounded down. Only a completed second is certain.
        if source is None and _timestamp(stamp) >= limit.replace(microsecond=0):
            break
        if _timestamp(stamp) > limit:
            break
        visible.append({"ordinal": row["ordinal"], "basis": row["basis"], "at": stamp, "sha256": row["sha256"]})
    return {"role": role, "cutoff": cutoff, "recorded_rows": visible,
            "scope": scope, "authority": "none",
            "unverified": ["model and version", "effective guidance", "supplied context",
                           "arrival at model", "tool calls and results", "delivery and effects"]}
