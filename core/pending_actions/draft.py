"""A draft turn may propose. It may not act.

Master Craftsman is marked by the owner-note id. Chief of Staff is marked by the
turn id and, once the run is attached, by the run id. Both marks are in this
process. A restart ends the live turn, the same way a spoken lookup's mark works.

The Chief of Staff list is every tool that acts on its own today. Reads stay
allowed. ``propose`` stays allowed: that is the proposal, not the change.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar

_LOCK = threading.Lock()
_MAX = 10000
_NOTES: "OrderedDict[str, None]" = OrderedDict()
_TURNS: "OrderedDict[str, None]" = OrderedDict()
_RUNS: "OrderedDict[str, None]" = OrderedDict()
_DRAFTING: ContextVar[bool] = ContextVar("pending_action_draft", default=False)

# These call _pending_tool_proposal. They offer a change. They do not perform it.
MC_PROPOSAL = frozenset({
    "minimoi_issue_comment",
    "minimoi_issue_create",
    "minimoi_issue_update",
    "minimoi_data_repair_ticket",
    "minimoi_lesson_propose",
    "minimoi_delegate_research",
    "minimoi_delegate_build",
    "minimoi_access_invite",
    "minimoi_guest_request_reject",
    "minimoi_build_log_set_status",
})

REFUSAL = ("This turn is a draft, so nothing that changes something was done. "
           "A proposal can be shown. It runs only after the owner approves that proposal.")

# Copied from the tool modules so admission does not import them. The slice 1 test
# reads those modules and fails if a new acting operation is missing here.
NATIVE = frozenset({"write", "edit", "exec", "apply_patch", "process"})
TASK_READ = frozenset({
    "repository_catalog", "repository_list", "repository_read", "repository_receipt",
    "planning_read", "planning_receipt", "status", "helper_result",
    "work_find", "work_read",
    "initiative_list", "initiative_read", "initiative_find", "initiative_doc_read",
})
TASK_WRITES = frozenset({
    "repository_save", "planning_create", "planning_update", "work_save",
    "initiative_file", "initiative_attach", "initiative_update", "initiative_doc_save",
    "initiative_attach_text", "ask_helper", "helper_review",
})
ACTION_READ = frozenset({"list", "get"})
ACTION_WRITES = frozenset({"open", "update", "comment", "close"})
BOARD_MUTATIONS = frozenset({"save", "update", "undo"})


class DraftRefused(Exception):
    def __init__(self, tool: str):
        super().__init__(tool)
        self.tool = tool
        self.code = "tool_draft"


def _keep(table: "OrderedDict[str, None]", key) -> None:
    if not isinstance(key, str) or not key:
        return
    with _LOCK:
        table[key] = None
        table.move_to_end(key)
        while len(table) > _MAX:
            table.popitem(last=False)


def _has(table: "OrderedDict[str, None]", key) -> bool:
    with _LOCK:
        return isinstance(key, str) and key in table


def mark_note(note_id: str) -> None:
    _keep(_NOTES, note_id)


def note_marked(note_id) -> bool:
    return _has(_NOTES, note_id)


def mark_turn(turn_id: str) -> None:
    _keep(_TURNS, turn_id)


def turn_marked(turn_id) -> bool:
    return _has(_TURNS, turn_id)


def mark_run(run_id: str) -> None:
    _keep(_RUNS, run_id)


def run_blocked(run_id) -> bool:
    return _has(_RUNS, run_id)


@contextmanager
def drafting():
    """The direct-path worker copies this into the draft turn. Server-held."""
    token = _DRAFTING.set(True)
    try:
        yield
    finally:
        _DRAFTING.reset(token)


def drafting_now() -> bool:
    return _DRAFTING.get() is True


def mc_allowed(note_id, tool: str) -> bool:
    """False only for a marked draft note and a tool that acts immediately."""
    if not note_marked(note_id):
        return True
    from core.mc_tools.read_only import READ_TOOLS
    return tool in READ_TOOLS or tool in MC_PROPOSAL


def admit_mc(note_id, tool: str) -> None:
    """Raise before the call is recorded. Unmarked notes are unchanged."""
    if not mc_allowed(note_id, tool):
        raise DraftRefused(tool)


def cos_blocked(name: str, op) -> bool:
    """True when this tool acts on its own and a draft must refuse it.

    Native tools (write, edit, exec, apply_patch, process) take no operation.
    ``cos_send_to_mc``, ``cos_send_telegram`` and ``cos_curator`` always act. Board mutations are save, update, and undo.
    ``cos_actions`` writes are everything outside its reads. ``cos_tasks`` writes
    are everything outside its reads except ``propose``.
    """
    # Native write, edit, exec, apply_patch, and process are not stopped here. The runtime
    # reports them and does not wait for a refusal. See the draft guard note in the spec.
    if name in NATIVE:
        return False
    if name in ("cos_send_to_mc", "cos_send_telegram", "cos_curator"):
        return True
    if name == "cos_board":
        return op in BOARD_MUTATIONS
    if name == "cos_actions":
        return op in ACTION_WRITES
    if name == "cos_tasks":
        return op in TASK_WRITES
    return False


def cos_acting():
    """Every (tool, operation) that acts on its own today. The draft test blocks each one."""
    rows = []
    rows.append(("cos_send_to_mc", "send"))
    rows.append(("cos_send_telegram", "send"))
    rows.append(("cos_curator", "save"))
    rows.extend(("cos_board", op) for op in sorted(BOARD_MUTATIONS))
    rows.extend(("cos_actions", op) for op in sorted(ACTION_WRITES))
    rows.extend(("cos_tasks", op) for op in sorted(TASK_WRITES))
    return tuple(rows)


def refused(name: str, op, *, turn_id=None, run_id=None) -> bool:
    """The listener's admission check. Unmarked turns are not refused here."""
    if not cos_blocked(name, op):
        return False
    return turn_marked(turn_id) or run_blocked(run_id)
