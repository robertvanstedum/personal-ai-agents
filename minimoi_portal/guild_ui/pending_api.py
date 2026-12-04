"""Chat approval for Master Craftsman's pending actions. The voice model is not this door.

A typed approval is accepted here and is not a turn in the queue. Ordinary messages
still go through the composer. Send now is not this route.
"""
from __future__ import annotations

from flask import jsonify, request

from core.pending_actions import flow
from core.pending_actions.roots import mc_store


def platform_sender():
    """The portal sends a message to an agent. A draft is not sent here."""

    def send(row):
        if not isinstance(row, dict) or row.get("kind") != "send":
            return None
        who = {"Claude Code": "claude-code", "Codex": "codex", "Grok": "grok"}.get(row.get("addressee") or "")
        if who is None:
            return None
        try:
            from . import agent_ask
            svc = agent_ask.service()
        except Exception:
            return None
        if svc is None:
            return None
        made = svc.ask({"id": row.get("conversation")}, {"text": row.get("text") or ""}, row["id"], [who])
        first = made[0] if made else {}
        if first.get("ok") and first.get("request_id"):
            return first["request_id"]
        return None

    return send


def _store():
    try:
        from . import agent_ask
        svc = agent_ask.service()
    except Exception:
        svc = None
    return mc_store(getattr(svc, "root", None) if svc is not None else None)


def _json(body, status=200):
    response = jsonify(body)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def claude_code_receiver(root):
    """Which Claude Code will get a saved send. A held lease is the managed helper. No lease is the desktop session."""
    if not root:
        return None
    try:
        from core.agent_requests.ledger import connection_owner
        owner = connection_owner(root, "claude-code")
    except Exception:
        return None
    if owner:
        return "Claude Code, the managed helper"
    return "Claude Code, the desktop session"


def _with_receiver(shown, root):
    if shown.get("addressee") != "Claude Code":
        return shown
    receiver = claude_code_receiver(root)
    if receiver:
        shown["receiver"] = receiver
    return shown


def list_pending(cid):
    store = _store()
    if store is None:
        return _json({"items": [], "count": 0, "available": False})
    shown = flow.listing(store, cid)
    try:
        from . import agent_ask
        svc = agent_ask.service()
        root = getattr(svc, "root", None) if svc is not None else None
    except Exception:
        root = None
    shown["items"] = [_with_receiver(item, root) for item in shown["items"]]
    return _json({**shown, "available": True})


def get_pending(cid, action_id):
    store = _store()
    if store is None:
        return _json({"error": "unavailable"}, 503)
    shown = flow.read_action(store, cid, action_id)
    if shown is None:
        return _json({"error": "gone", "spoken": flow.GONE_LINE}, 404)
    return _json(shown)


def reply_pending(cid):
    store = _store()
    body = request.get_json(silent=True) or {}
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    if store is None:
        return _json({"handled": False, "available": False})
    result = flow.take_reply(store, conversation=cid, text=text, is_latest=flow.owner_latest(store, cid),
                             owner="owner", sender=platform_sender(), source="chat")
    return _json(result)


def approve_pending(cid, action_id):
    store = _store()
    if store is None:
        return _json({"handled": False, "available": False}, 503)
    body = request.get_json(silent=True) or {}
    expected = body.get("text_hash") if isinstance(body.get("text_hash"), str) else None
    return _json(flow.approve(store, cid, action_id, sender=platform_sender(), expected_hash=expected))


def drop_pending(cid, action_id):
    store = _store()
    if store is None:
        return _json({"handled": False, "available": False}, 503)
    return _json(flow.drop(store, cid, action_id))


def edit_pending(cid, action_id):
    """The Edit button: the new words replace that one action. The old id cannot be approved."""
    store = _store()
    if store is None:
        return _json({"handled": False, "available": False}, 503)
    body = request.get_json(silent=True) or {}
    text = body.get("text") if isinstance(body.get("text"), str) else ""
    row = store.get(cid, action_id)
    if row is None or row.get("state") != "pending":
        return _json({"handled": True, "outcome": "gone", "spoken": flow.GONE_LINE})
    waiting = store.pending(cid)
    if len(waiting) != 1 or waiting[0]["id"] != action_id:
        from core.pending_actions.classify import classify
        reading = classify(text)
        if reading is not None and reading.kind == "empty":
            return _json({"handled": True, "outcome": "empty", "spoken": flow.EMPTY_LINE})
        store.drop(cid, action_id)
        made = flow.consider(store, conversation=cid, partner="mc", owner="owner", text=text, source="chat")
        if made is None or made.get("outcome") == "private":
            saved = store.save(conversation=cid, owner="owner", kind=row.get("kind") or "send", text=text,
                               addressee=row.get("addressee"), source="chat")
            from core.pending_actions.store import present
            from core.pending_actions.classify import saved_line
            spoken = saved_line(row.get("addressee"), text) if row.get("addressee") else flow.SAVED_LINE
            return _json({"handled": True, "outcome": "saved", "replaced": action_id,
                          "action": present(saved, full=True), "spoken": spoken})
        made["replaced"] = action_id
        return _json(made)
    result = flow.change(store, cid, text, owner="owner", source="chat")
    return _json(result)


RULES = (
    ("/conversations/<cid>/pending", "api_pending_list", list_pending, ["GET"]),
    ("/conversations/<cid>/pending/reply", "api_pending_reply", reply_pending, ["POST"]),
    ("/conversations/<cid>/pending/<action_id>", "api_pending_get", get_pending, ["GET"]),
    ("/conversations/<cid>/pending/<action_id>/approve", "api_pending_approve", approve_pending, ["POST"]),
    ("/conversations/<cid>/pending/<action_id>/drop", "api_pending_drop", drop_pending, ["POST"]),
    ("/conversations/<cid>/pending/<action_id>/edit", "api_pending_edit", edit_pending, ["POST"]),
)
