"""Spoken lookups: MC turns whose tools may only read (Robert, 8 Nov 2026: "I don't need you to ask me for permission to
read things, maybe just to write things").

The voice runs a lookup without his yes. Its owner note is marked here, in this process, before the turn is sent; the
tool service (a thread of the same portal process, see fence.py) admits on such a turn only the tools in READ_TOOLS, and
refuses every other one before it is recorded, so nothing changes and no quota is spent. A portal restart forgets the
marks, and it also ends every live turn (tool_portal_restarted), so a lookup's turn never outlives its mark.

A meeting that also has Claude Code or Codex in it is marked too (specs/mm13-candidate-1223.md section 11): their words
are in MC's prompt, so on top of the reads it admits only the tools in CARD_TOOLS, which change nothing until the owner
confirms the card with its code. Each mark keeps its reason, so MC tells the owner the right one.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from .policy import HANDLERS

_LOCK = threading.Lock()
_MARKED: "OrderedDict[str, str]" = OrderedDict()
LOOKUP, MEETING = "tool_read_only", "tool_meeting_read_only"
_MAX = 10000

# Tools that only read: tier 1 alone, with no read-back to verify (nothing is written). Clarify asks him a question on
# the Board and recover restores a file, so neither is a lookup.
READ_TOOLS = frozenset(h.tool for h in HANDLERS.values() if h.tiers == frozenset({1}) and h.verify is None) - {
    "minimoi_clarify_action", "minimoi_artifact_recover"}


# What MC may propose in a meeting with workshop agents: a ticket or a Build Log status. Every one is tier 3 (policy.py), so its effect runs only from the owner's exact yes. A tool not named here is
# refused, a new one included. Left out on purpose: minimoi_guest_request_reject, minimoi_access_invite and
# minimoi_lesson_propose, because a yes would change the live system from inside the meeting; and minimoi_delegate_research
# and minimoi_delegate_build, because a yes in a meeting starts nothing (mc_rooms_bridge._proposals) and uses the card up.
CARD_TOOLS = frozenset({"minimoi_issue_create", "minimoi_issue_update", "minimoi_issue_comment", "minimoi_data_repair_ticket",
                        "minimoi_build_log_set_status"})


def mark(note_request_id: str, reason: str = LOOKUP) -> None:
    if not isinstance(note_request_id, str) or not note_request_id:
        return
    with _LOCK:
        _MARKED[note_request_id] = reason
        _MARKED.move_to_end(note_request_id)
        while len(_MARKED) > _MAX:
            _MARKED.popitem(last=False)


def marked(note_request_id) -> bool:
    with _LOCK:
        return note_request_id in _MARKED


def reason(note_request_id) -> str:
    """The refusal code for this note's turn."""
    with _LOCK:
        return _MARKED.get(note_request_id, LOOKUP)


def allowed(note_request_id, tool: str) -> bool:
    """Whether ``tool`` may run on the turn of this owner note."""
    if tool in READ_TOOLS or not marked(note_request_id):
        return True
    return tool in CARD_TOOLS and reason(note_request_id) == MEETING
