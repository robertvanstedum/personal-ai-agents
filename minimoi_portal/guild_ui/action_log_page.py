"""The owner's Actions page and its routes (specs/action-log.md): his one view of every action and note.

    GET  /guild/actions              the page; 404 unless MINIMOI_ACTION_LOG is on
    GET  /api/v1/action-log          the list: view (all | daily), agent, type, open_only, query, offset
    GET  /api/v1/action-log/<id>     one action with its comments, history and reminder
    POST /api/v1/action-log          one change: {operation, arguments, idempotency_key}

Chief of Staff's Actions tab shows the same page and routes under an address of its own (cos_actions.py).

This module holds no rows. The Action Log is kept by the partnership task service; each route here is one call to it,
made with the portal's principal seat and signed for the signed-in owner over the exact bytes (tasks_owner_api._client),
so only a click by the owner himself acts as the owner.

Guarantees:
- Every route is owner-only, and a write passes the portal's own write checks first (CSRF, body size, record mode,
  idempotency key).
- The idempotency key of the opened form is the operation id sent to the service, so a repeated click or a retry
  after a lost answer returns the first result and saves nothing twice.
- "Saved" is said only when the service answered with the action. A refusal says nothing was changed. An answer that
  did not arrive says the outcome is not known, and the list is never shown as empty in its place.

Refuses: operations that are not the owner's on this page (``reminder_sent`` belongs to the deliverer).
"""
from __future__ import annotations

import os
import re

from flask import abort, jsonify, render_template, request

from core.action_log_flag import action_log_on

from . import owner_page
from .security import json_error

OPERATIONS = ("open", "update", "comment", "close", "reopen", "share", "pick")
_ID = re.compile(r"(act-[0-9a-f]{32}|IF-[A-Za-z0-9_-]{1,64})")
_AGENT = re.compile(r"[a-z][a-z0-9-]{1,40}")
_WORDS = {
    "not_found": ("not_found", "That action is not on your list any more. Refresh to see the current list.", 404),
    "revision_conflict": ("conflict", "That action changed while you were looking at it. Nothing was changed. "
                                      "Refresh and try again.", 409),
    "operation_id_reused": ("conflict", "That form was already used for another change. Nothing was changed. "
                                        "Refresh and try again.", 409),
    "closed": ("closed", "That action is closed. Reopen it first. Nothing was changed.", 409),
    "use_close_to_finish": ("invalid", "To finish an action, close it. Nothing was changed.", 422),
    "next_move_cannot_see_it": ("invalid", "The next move can only go to someone who can see the action. Share it "
                                           "with them first. Nothing was changed.", 422),
    "action_log_disabled": ("unavailable", "The Action Log is not switched on here.", 409),
    "action_log_unavailable": ("unavailable", "This portal is not yet allowed to use the Action Log.", 409),
}


def enabled(environ=None) -> bool:
    return action_log_on(os.environ if environ is None else environ)


def nav_state() -> dict:
    """What every Guild page needs to draw the Actions tab: only whether it shows."""
    return {"on": enabled()}


@owner_page
def page():
    if not enabled():
        abort(404)
    from .pages import _context
    return render_template("guild_floor/action_log.html", **_context("actions", "Actions", "Actions", page_open=True))


def _client():
    if not enabled():
        return None, json_error("unavailable", "The Action Log is not switched on here.", 404)
    from . import tasks_owner_api
    client = tasks_owner_api._client()
    if client is None:
        return None, json_error("unavailable", "The Action Log is not connected here.", 409)
    return client, None


def _refused(code, changed=True):
    if code in _WORDS:
        return json_error(*_WORDS[code])
    tail = " Nothing was changed." if changed else ""
    return json_error("refused", f"The Action Log refused that ({code}).{tail}", 422, reason=code)


def _read(operation, arguments):
    from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
    client, refusal = _client()
    if refusal is not None:
        return refusal
    try:
        return jsonify(client.action_log(operation, arguments))
    except TaskServiceRefused as exc:
        return _refused(exc.code, changed=False)
    except TaskServiceUnavailable:
        return json_error("unavailable", "The Action Log could not be read just now. Try Refresh.", 503)


def listing():
    q = request.args
    arguments = {"view": q.get("view", "all"), "open_only": q.get("open_only", "1") != "0"}
    if arguments["view"] not in ("all", "daily"):
        return json_error("invalid", "view is all or daily.", 422)
    if q.get("agent"):
        if not _AGENT.fullmatch(q["agent"]):
            return json_error("invalid", "agent is an agent's id.", 422)
        arguments["agent"] = q["agent"]
    if q.get("type"):
        if q["type"] not in ("action", "note"):
            return json_error("invalid", "type is action or note.", 422)
        arguments["type"] = q["type"]
    if q.get("query", "").strip():
        arguments["query"] = q["query"].strip()[:200]
    try:
        arguments["offset"] = max(0, int(q.get("offset", "0")))
    except ValueError:
        return json_error("invalid", "offset is a number.", 422)
    return _read("list", arguments)


def one(action_id):
    if not _ID.fullmatch(action_id):
        return json_error("not_found", "No such action.", 404)
    return _read("get", {"id": action_id})


def change():
    from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
    from . import api
    client, refusal = _client()
    if refusal is not None:
        return refusal
    refusal, body = api._write_body()              # size, CSRF, record mode, JSON object, idempotency key
    if refusal is not None:
        return refusal
    operation, arguments = body.get("operation"), body.get("arguments")
    if operation not in OPERATIONS or not isinstance(arguments, dict):
        return json_error("invalid", f"operation is one of {', '.join(OPERATIONS)}; arguments is an object.", 422)
    try:
        out = client.action_log(operation, arguments, operation_id="own-" + body["_key"])
    except TaskServiceRefused as exc:
        return _refused(exc.code)
    except TaskServiceUnavailable:
        return json_error("uncertain", "The Action Log did not confirm that change. Refresh to see whether it was "
                          "saved before trying again.", 503)
    return jsonify(result="saved", action=out["action"], receipt_id=out.get("receipt_id"))


RULES = [
    ("/action-log", "api_action_log_list", listing, ["GET"]),
    ("/action-log", "api_action_log_change", change, ["POST"]),
    ("/action-log/<action_id>", "api_action_log_one", one, ["GET"]),
]
