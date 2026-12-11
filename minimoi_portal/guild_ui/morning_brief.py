"""The morning record in Master Craftsman's turn (INIT-2026-0029 block 7).

The owner asks how things are; this attaches the record plain code gathered that morning (core/morning/record.py,
written by scripts/morning/gather.py) as read-only DATA. Nothing is sent on its own clock and no model runs
unasked. The owner's turn only. A host that gathers no record has no ``morning`` folder and gets nothing at all;
``MINIMOI_MC_MORNING=0`` turns it off. Never able to fail the turn.
"""
from __future__ import annotations

import re
import threading
import time
from pathlib import Path

ROOT = "/app/runtime/mc-observations/morning"          # the portal's mc-observations volume

# Narrower than context_trim's status words: the record is several thousand characters, so only a question about how
# things stand as a whole brings it.
ASKS = re.compile(
    r"\bhow(?:'s|’s| is| are)\s+(?:things|everything|it going|we doing|minimoi|the house)\b"
    r"|\bhow\s+(?:do things stand|goes it)\b"
    # The other order, "tell me how things are" (11 Dec: the owner's own words, and nothing was attached). Only where the
    # question ends there, so "how things are organised" is not it.
    # It must be asked for ("tell me how ...", "how things are?"), not stated ("that is just how things are.").
    r"|(?:\b(?:tell|show|give|brief|update)\s+(?:me|us)(?:\s+(?:about|on))?\s+|\b(?:update|word|rundown)\s+on\s+"
    r"|\b(?:want|like|need)\s+to\s+know\s+|\blet\s+me\s+know\s+|\bcheck\s+|^\W*(?:(?:so|and|ok|okay|now|mc)\W+)?)"
    r"how\s+(?:things|everything|minimoi|the house)\s+(?:are|is|stand|stands)(?:\s+(?:going|looking))?"
    r"(?=\s*(?:$|[.?!,;:]|today\b|this morning\b|now\b|with (?:you|us|minimoi|the house)\b|here\b|there\b))"
    r"|\bhow\s+(?:things|everything|minimoi|the house)\s+(?:are|is|stand|stands)(?:\s+(?:going|looking))?"
    r"(?:\s+(?:today|now|this morning))?\s*\?"
    r"|\b(?:morning|daily)\s+(?:record|brief(?:ing)?|report|round)\b"
    r"|\b(?:what|anything)\b[^.?!\n]{0,30}\b(?:needs?|waiting (?:on|for))\s+(?:me|my attention)\b"
    r"|^\W*status\W*$"
    r"|\bwie\s+(?:läuft|laeuft|steht)(?:'s|’s| es| alles)?\b",
    re.I)


def asks(owner_text) -> bool:
    return isinstance(owner_text, str) and bool(ASKS.search(owner_text))


def _root(principal, environ) -> str:
    """The record folder when this turn may have it, else "": the owner, not switched off, and a host that gathers."""
    from . import jobs_health
    if environ.get("MINIMOI_MC_MORNING") == "0" or not principal or principal != jobs_health._owner(environ):
        return ""
    root = environ.get("MINIMOI_MC_MORNING_DIR") or ROOT
    return root if Path(root).is_dir() else ""


# What follows a question about how things stand ("yes, look at the first one") needs the same record. It stays with that
# conversation for a few more of the owner's messages, for a short while. In memory: after a restart he asks again.
FOLLOW_UPS, FOLLOW_UP_S = 3, 30 * 60
# One turn can build its text more than once (a stream's pre-check, then its dispatch): the same words again this soon
# are that turn, and count once.
SAME_TURN_S = 10
_asked, _asked_lock = {}, threading.Lock()
STILL = "[Attached again because your last answers were about it. Use it only if this message follows on from it.]\n"


def _follow_up(key, asked_now, said, clock) -> bool:
    """Whether this message follows a question that brought the record, counting it; a new question starts over."""
    with _asked_lock:
        for old in [k for k, row in _asked.items() if clock - row[0] > FOLLOW_UP_S]:
            del _asked[old]
        if asked_now:
            _asked[key] = (clock, FOLLOW_UPS, None, 0)
            return False
        at, left, last, last_at = _asked.get(key, (0, 0, None, 0))
        if last == said and clock - last_at <= SAME_TURN_S:
            return True
        if left <= 0:
            return False
        _asked[key] = (at, left - 1, said, clock)
        return True


def refresh_root(principal, environ) -> str:
    """The record's folder for the owner (where a request for a new one is left), or ""."""
    return _root(principal, environ)


def block(principal, owner_text, *, environ, now=None, conversation=None, clock=None) -> str:
    try:
        root = _root(principal, environ)
        if not root:
            return ""
        asked = asks(owner_text)
        again = bool(conversation) and _follow_up((principal, conversation), asked, owner_text,
                                                  time.monotonic() if clock is None else clock)
        if not (asked or again):
            return ""
        from core.morning import record
        from utils.payment_scrub import scrub
        return ("" if asked else STILL) + scrub(record.words(root, now=now))
    except Exception:                                   # noqa: BLE001 - the turn goes on
        return "[MiniMoi morning record: it could not be read on this turn. Say so if asked how things are.]"


def carries_outside_words(block: str) -> bool:
    """Whether the block says part of it may be others' words (core/morning/record.OUTSIDE): a record written before
    parts declared their origin, or a part that does not. Today's gathering keeps only the platform's own."""
    from core.morning import record
    return record.OUTSIDE in block


def voice_summary(principal, *, environ, now=None) -> str:
    """The same record in a few words for the voice status digest: "" where there is none to read."""
    root = _root(principal, environ)
    if not root:
        return ""
    from core.morning import record
    from utils.payment_scrub import scrub
    return scrub(record.short(root, now=now))
