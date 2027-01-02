"""Spoken lookups: MC turns whose tools may only read (Robert, 8 Nov 2026: "I don't need you to ask me for permission to
read things, maybe just to write things").

The voice runs a lookup without his yes. Its owner note is marked here, in this process, before the turn is sent; the
tool service (a thread of the same portal process, see fence.py) admits on such a turn only the tools in READ_TOOLS, and
refuses every other one before it is recorded, so nothing changes and no quota is spent. A portal restart forgets the
marks, and it also ends every live turn (tool_portal_restarted), so a lookup's turn never outlives its mark.

Every Guildhall meeting turn is marked too: a meeting is talk only (specs/mm13-path2.md section 3). Each mark keeps its
reason, so MC tells the owner the right one.
"""
from __future__ import annotations

import threading
from collections import OrderedDict

from .policy import HANDLERS

_LOCK = threading.Lock()
_MARKED: "OrderedDict[str, str]" = OrderedDict()
LOOKUP, MEETING, ASSURANCE = "tool_read_only", "tool_meeting_read_only", "tool_assurance_read_only"
# File and record reads the assurance worker may make. Recall and the Vault stay closed: they reach ordinary chats.
ASSURANCE_TOOLS = frozenset({
    "minimoi_shared_lookup", "minimoi_work_read", "minimoi_planning_read", "minimoi_initiative_read",
    "minimoi_repository_read", "minimoi_agent_notes", "minimoi_actions_read",
})
_MAX = 10000

# Tools that only read: tier 1 alone, with no read-back to verify (nothing is written). Clarify asks him a question on
# the Board and recover restores a file, so neither is a lookup.
READ_TOOLS = frozenset(h.tool for h in HANDLERS.values() if h.tiers == frozenset({1}) and h.verify is None) - {
    "minimoi_clarify_action", "minimoi_artifact_recover"}
# Off in a meeting although it only reads: it asks the host to start a job.
NOT_IN_A_MEETING = frozenset({"minimoi_morning_refresh"})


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
    if not marked(note_request_id):
        return True
    if reason(note_request_id) == ASSURANCE:
        return tool in ASSURANCE_TOOLS
    return tool in READ_TOOLS and not (reason(note_request_id) == MEETING and tool in NOT_IN_A_MEETING)
