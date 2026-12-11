"""The morning record in Master Craftsman's turn (INIT-2026-0029 block 7).

The owner asks how things are; this attaches the record plain code gathered that morning (core/morning/record.py,
written by scripts/morning/gather.py) as read-only DATA. Nothing is sent on its own clock and no model runs
unasked. The owner's turn only. A host that gathers no record has no ``morning`` folder and gets nothing at all;
``MINIMOI_MC_MORNING=0`` turns it off. Never able to fail the turn.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = "/app/runtime/mc-observations/morning"          # the portal's mc-observations volume

# Narrower than context_trim's status words: the record is several thousand characters, so only a question about how
# things stand as a whole brings it.
ASKS = re.compile(
    r"\bhow(?:'s|’s| is| are)\s+(?:things|everything|it going|we doing|minimoi|the house)\b"
    r"|\bhow\s+(?:do things stand|goes it)\b"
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


def block(principal, owner_text, *, environ, now=None) -> str:
    try:
        root = _root(principal, environ) if asks(owner_text) else ""
        if not root:
            return ""
        from core.morning import record
        from utils.payment_scrub import scrub
        return scrub(record.words(root, now=now))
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
