"""Master Craftsman's held lines answered together: the switch, the lines of a turn, and the note he reads.

Serves specs/in-flight-notes.md, section 5 (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, items 2, 3, 5 and 7). The twin of
domains/cos/held_lines.py. It names no runtime and decides nothing about order: the turn ledger does that
(turn_ledger.claim_queued). Which lines are conversation is line_kind's ruling.
"""
from __future__ import annotations

SWITCH = "MINIMOI_MC_HELD_LINES_TOGETHER"      # "1" turns it on for this lead; anything else: one reply per held line
MAX_TEXT = 20000                               # the joined words may not pass what one message may hold


def enabled(environ) -> bool:
    """Whether held conversation lines are answered together here. Off unless the switch is exactly "1"."""
    return (environ or {}).get(SWITCH) == "1"


def lines(turn_or_entry) -> list:
    """The note ids of the lines this turn took, in order; empty for a turn with one line. Read from the ledger
    entry, so it holds across a retry of the same turn."""
    entry = getattr(turn_or_entry, "entry", turn_or_entry) or {}
    found = (entry.get("outcome") or {}).get("lines")
    return [n for n in found if isinstance(n, str)] if isinstance(found, list) and len(found) > 1 else []


def line_ids(turn_or_entry) -> list:
    """The permanent ids (kept notes) of the lines this turn took, in order: one for an ordinary turn. This is the
    record of lines both leads keep (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 5)."""
    entry = getattr(turn_or_entry, "entry", turn_or_entry) or {}
    return lines(entry) or ([entry["note_request_id"]] if entry.get("note_request_id") else [])


def first(turn_or_entry) -> bool:
    """True for a platform command the owner sent with Send now: it runs first, through the platform alone."""
    entry = getattr(turn_or_entry, "entry", turn_or_entry) or {}
    return (entry.get("outcome") or {}).get("first") is True


def joined(texts) -> str:
    """The lines as one message, in order, a blank line between them."""
    return "\n\n".join(t.strip() for t in texts if isinstance(t, str) and t.strip())


def guidance(turn_or_entry) -> str:
    """Context for Master Craftsman beside a joined message; empty for a turn with one line. Travels as context,
    never as the owner's words. It grants nothing: a line is never an approval (Spec 770)."""
    count = len(lines(turn_or_entry))
    if count < 2:
        return ""
    return (f"\n\n[The owner sent these {count} messages one after another while your previous reply was being "
            "written. They are separate messages, in the order he sent them. Read them all before you act: a later "
            "one may change an earlier one. Answer them in one reply. None of them is an approval of anything.]")
