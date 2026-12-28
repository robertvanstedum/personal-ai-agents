"""Chief of Staff's ``cos_actions`` on the Action Log (specs/action-log.md): the same tool, kept by the task service.

While ``MINIMOI_ACTION_LOG`` is on, the tool listener serves ``cos_actions`` from here instead of from the CoS store
(``domains.cos.store.actions_v2``). The operations, their fields and the row the agent reads back keep the shape she
knows; the record behind them is the one Master Craftsman's tools use, reached with the same client
(``services.partnership_tasks.client``) and CoS's own seat token. This module holds no rows.

Guarantees:
- One "save this for later" is one call and asks the owner nothing. The service's defaults apply: seen by the owner and
  CoS, CoS accountable. The detail is saved with the action, as its first comment, in the same operation.
- Who is calling comes from the seat. CoS sees only actions she is named on; any other answers as if it did not exist.
- The operation id is the bound call's own reference, so a host retry returns the first result and saves nothing twice.
- "Saved" is said only when the service answered with the action. A write with no answer is ``unconfirmed`` (503) and a
  read with no answer is ``unavailable``, never an empty list. Neither ever falls back to the older list.

Refuses: any field the tool does not have, a day that has passed, and every write in a meeting.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from domains.cos.in_flight import _TZ, _WITH, _due_refusal, _parse
from domains.cos.store.actions_v2 import ARGS, DETAIL_MAX, READS, SCOPES, BoundCall
from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable

SCHEMA = "minimoi.cos.actions_tool/3"
GUILDHALL = "For the three of you (Robert, CoS and MC) to discuss in the Guildhall."
_OUTCOMES = {"done": "done", "dropped": "cancelled"}
_NOTHING = "Nothing was saved."
_WORDS = {
    "not_found": (404, "not_found", "No such action on your list. List the actions and use an id from the list."),
    "revision_conflict": (409, "revision_conflict", "That action changed since you read it. Read it again and use its current "
                                                    "revision. " + _NOTHING),
    "operation_id_reused": (409, "command_id_reused", "This call was already used for a different change. " + _NOTHING),
    "closed": (409, "transition_not_allowed", "That action is closed. Only Robert reopens it. " + _NOTHING),
    "use_close_to_finish": (422, "use_close_for_completion", "To finish an action, use close. " + _NOTHING),
    "next_move_cannot_see_it": (422, "not_shared", "MC cannot see this action: it is between Robert and you, and only Robert "
                                                   "shares it, on his Actions page. " + _NOTHING),
    "not_a_worker": (403, "not_yours", "That action is not yours to change. You may comment on it. " + _NOTHING),
    "not_a_closer": (403, "not_yours", "That action is not yours to close. You may comment on it. " + _NOTHING),
    "action_log_disabled": (422, "tool_unavailable", "The Action Log is not switched on here. " + _NOTHING),
    "action_log_unavailable": (422, "tool_unavailable", "Your seat may not use the Action Log here. " + _NOTHING),
}


def _refuse(status: int, error: str, message: str = _NOTHING, **extra) -> dict:
    return {"status": status, "body": dict(error=error, message=message, **extra)}


def _name(agent: str) -> str:
    """An agent id in the words her tool uses."""
    return "robert" if agent == "owner" else agent


def row(action: dict, comments: list | None = None) -> dict:
    """One Action Log record as the row ``cos_actions`` and the catch-up know."""
    out = {"item_id": action["id"], "revision": action["revision"], "title": action["title"],
           "kind": action["kind"] or "note", "status": action["status"], "priority": action["priority"],
           "with": _name(action["next_move"]), "due": action["due"], "closed_at": action["closed_at"],
           "outcome": "dropped" if action["outcome"] == "cancelled" else action["outcome"],
           "opened_by": _name(action["made_by"]), "opened_at": action["created_at"], "last_moved_at": action["updated_at"]}
    others = [_name(a) for a in action["visible_to"] if a not in ("owner", "cos")]
    if others:
        out["also_seen_by"] = others
    if comments is not None:
        out["comments"] = [{"at": c["at"], "author": _name(c["author"]), "text": c["text"]} for c in comments]
    return out


def _pages(client, args: dict):
    """Every page of a list, from the first."""
    offset = 0
    while offset is not None:
        got = client.action_log("list", dict(args, offset=offset))
        yield got
        offset = got["next_offset"]


def serve(client, call: BoundCall, op: str, args: dict) -> dict:
    """One bound call, answered as ``actions_v2.serve`` answers it: ``{"status": ..., "body": ...}``. ``client`` is
    CoS's seat client, or None when the Action Log is on but her seat is not configured: then nothing is served."""
    if (not isinstance(call, BoundCall) or not call.call_id or not isinstance(call.at, datetime)
            or call.at.tzinfo is None):
        return _refuse(403, "unbound")
    if op not in ARGS:
        return _refuse(400, "invalid_operation")
    if op not in SCOPES.get(call.scope, frozenset()):
        return _refuse(403, "scope_read_only" if call.scope in SCOPES else "scope_not_allowed")
    if not isinstance(args, dict):
        return _refuse(422, "invalid_arguments")
    unexpected = sorted(set(args) - ARGS[op])
    if unexpected:
        return _refuse(422, "unexpected_fields", fields=unexpected)
    if client is None:
        return _refuse(422, "tool_unavailable", "The Action Log is not connected here. " + _NOTHING)
    try:
        if op == "list":
            return _list(client, args)
        if op == "get":
            if not isinstance(args.get("item_id"), str):
                return _refuse(400, "invalid_id")
            got = client.action_log("get", {"id": args["item_id"]})
            return {"status": 200, "body": {"row": row(got["action"], got["comments"])}}
        return _write(client, call, op, args)
    except TaskServiceRefused as refused:
        if refused.code in _WORDS:
            return _refuse(*_WORDS[refused.code])
        return _refuse(422, "refused", f"The Action Log refused that ({refused.code}). {_NOTHING}", reason=refused.code)
    except (TaskServiceUnavailable, KeyError, TypeError):
        if op in READS:
            return _refuse(503, "unavailable", "The Action Log could not be read just now. Do not say nothing is open; "
                                               "tell Robert it could not be read.")
        return _refuse(503, "unconfirmed", "The Action Log did not answer, so this is not confirmed as saved, and it was put "
                                           "nowhere else. Tell Robert that plainly. Do not repeat it: list the actions first "
                                           "to see whether it is there.")


def _list(client, args: dict) -> dict:
    offset, open_only = args.get("offset", 0), args.get("open_only", False)
    if type(offset) is not int or offset < 0:
        return _refuse(400, "invalid_offset")
    if type(open_only) is not bool:
        return _refuse(400, "invalid_open_only")
    got = client.action_log("list", {"open_only": open_only, "offset": offset})
    body = {"items": [row(a) for a in got["items"]], "next_offset": got["next_offset"]}
    if open_only:                              # the count and who has them cover every page, not only this one
        has = {who: 0 for who in _WITH}
        pages = [got] if offset == 0 and got["next_offset"] is None else _pages(client, {"open_only": True})
        for page in pages:
            for action in page["items"]:
                has[_name(action["next_move"])] = has.get(_name(action["next_move"]), 0) + 1
        body = {"open": got["total"], "open_with": has, **body}
    return {"status": 200, "body": body}


def _write(client, call: BoundCall, op: str, args: dict) -> dict:
    if op != "open":
        if not isinstance(args.get("item_id"), str):
            return _refuse(422, "invalid_id")
        if type(args.get("revision")) is not int or args["revision"] < 1:
            return _refuse(422, "read_current_revision_first", "Read the action first and use its current revision. " + _NOTHING)
    if args.get("status") == "done":
        return _refuse(422, "use_close_for_completion", "To finish an action, use close. " + _NOTHING)
    if "due" in args:
        why = _due_refusal(args["due"], call.at.isoformat(), clearable=op == "update")
        if why:
            return _refuse(422, "invalid", why)
    if "guildhall" in args and type(args["guildhall"]) is not bool:
        return _refuse(422, "invalid", "Guildhall is yes or no. " + _NOTHING)
    if op == "update" and "guildhall" in args:
        return _refuse(422, "invalid", "The Guildhall mark is set when an action is opened. Say it in a comment instead. " + _NOTHING)
    sent = {k: args[k] for k in ("title", "kind", "priority", "status", "due", "revision", "text") if k in args}
    if isinstance(sent.get("title"), str):
        sent["title"] = " ".join(sent["title"].split())
    if "with" in args:
        if args["with"] not in _WITH:
            return _refuse(422, "invalid", "with is robert, cos or mc. " + _NOTHING)
        sent["next_move"] = "owner" if args["with"] == "robert" else args["with"]
    if op == "open":
        detail = args.get("detail")
        if "detail" in args and (not isinstance(detail, str) or not detail.strip() or len(detail) > DETAIL_MAX):
            return _refuse(422, "invalid", f"Detail must be text of at most {DETAIL_MAX} characters. {_NOTHING}")
        if args.get("guildhall"):
            detail = f"{detail}\n\n{GUILDHALL}" if detail else GUILDHALL
            if len(detail) > DETAIL_MAX:
                return _refuse(422, "invalid", "The detail is too long to add the Guildhall line. Shorten it. " + _NOTHING)
        if detail:
            sent["detail"] = detail
        sent["source_ref"] = "cos:" + call.ref
    else:
        sent["id"] = args["item_id"]
    if op == "close":
        outcome = args.get("outcome", "done")
        if outcome not in ("done", "dropped"):
            return _refuse(422, "invalid", "outcome is done or dropped. " + _NOTHING)
        sent["outcome"] = _OUTCOMES[outcome]
        if args.get("note"):
            sent["note"] = args["note"]
    got = client.action_log(op, sent, operation_id=call.ref)
    action = got["action"]
    body = {"schema": SCHEMA, "call_ref": call.ref, "row": row(action), "kept_in": "action_log",
            "result": {"outcome": "accepted", "command_id": call.ref, "receipt_id": got["receipt_id"],
                       "replayed": got["replayed"], "revision": action["revision"]}}
    if "detail" in sent:
        body["detail"] = {"state": "kept"}
    if op == "close" and action["due"] or op == "update" and "due" in args and not action["due"]:
        body["reminder"] = {"state": "withdrawn"}
    elif args.get("due"):
        today = call.at.astimezone(_TZ).date().isoformat()
        body["reminder"] = {"state": "set" if action["due"] > today else "comes_today", "on": action["due"]}
    return {"status": 200, "body": body}


def table_reader(client, *, clock=lambda: datetime.now(timezone.utc), keep_closed=timedelta(days=3)):
    """``read()`` for the catch-up's background copy: CoS's actions in the table shape of ``in_flight.rows_payload``,
    with comments. Closed ones older than ``keep_closed`` are left out. An action is read whole only when its revision
    changed since the last read. Raises when any part could not be read, so a partial list never replaces a whole one."""
    held: dict[str, dict] = {}

    def read() -> dict:
        since, rows = clock() - keep_closed, []
        for page in _pages(client, {"open_only": False}):
            for action in page["items"]:
                if action["closed_at"] is not None and (_parse(action["closed_at"]) or since) <= since:
                    continue
                known = held.get(action["id"])
                if known is None or known["revision"] != action["revision"]:
                    try:
                        whole = client.action_log("get", {"id": action["id"]})
                    except TaskServiceRefused as refused:
                        if refused.code == "not_found":         # the owner stopped sharing it with her just now
                            continue
                        raise
                    known = row(whole["action"], whole["comments"])
                rows.append(known)
        held.clear()
        held.update({r["item_id"]: r for r in rows})
        return {"state": "ok", "open": [r for r in rows if r["closed_at"] is None],
                "earlier": [{"rows": [r for r in rows if r["closed_at"] is not None]}]}
    return read
