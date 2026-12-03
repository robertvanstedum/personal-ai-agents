"""The one set of approval words, for every kind of waiting item.

A bare "yes" is only the moment he was just asked. "approved", "approve it", and
"send it" approve the one waiting action. Naming which, or "approve both", is how
he picks when more than one is waiting. "yes" plus an existing card or proposal
code still works.
"""
from __future__ import annotations

import re

_YES = frozenset({"yes", "yep", "yeah"})
_APPROVED = frozenset({"approved", "approve it", "send it"})
_BOTH = frozenset({"approve both", "approve them both", "approve all"})
_DROP = frozenset({"drop", "drop it"})
_CHANGE = re.compile(r"^change it:\s*(?P<words>\S.*?)\s*$", re.I)
_NAMED = re.compile(r"^approve the one to\s+(?P<who>.+?)\s*$", re.I)
_ALIAS = re.compile(r"^yes[, ]+(?P<code>[A-Za-z]-[A-Za-z0-9]{4})\s*$", re.I)


def _flat(text: str) -> str:
    return " ".join((text or "").split()).strip(" .!?").casefold()


def parse(text: str):
    """``(op, argument)`` or None when these words approve nothing.

    Ops: yes, approved, approve_all, approve_named, alias, change, drop.
    """
    raw = " ".join((text or "").split())
    if not raw:
        return None
    changed = _CHANGE.match(raw)
    if changed:
        return "change", changed.group("words").strip()
    flat = _flat(raw)
    if flat in _DROP:
        return "drop", None
    if flat in _BOTH:
        return "approve_all", None
    named = _NAMED.match(flat)
    if named:
        return "approve_named", named.group("who").strip()
    alias = _ALIAS.match(raw.strip(" .!?"))
    if alias:
        return "alias", alias.group("code").upper()
    if flat in _YES:
        return "yes", None
    if flat in _APPROVED:
        return "approved", None
    return None
