"""Chat approval for Master Craftsman's pending actions. The voice model is not this door.

A typed approval is accepted here and is not a turn in the queue. Ordinary messages
still go through the composer. Send now is not this route.
"""
from __future__ import annotations

from flask import jsonify, request

from core.pending_actions import flow
from core.pending_actions.roots import mc_store


def _asks():
    try:
        from . import agent_ask
        return agent_ask.service()
    except Exception:
        return None


def platform_sender():
    """The portal sends a message to an agent. A draft is not sent here.

    A task the managed helper cannot do is not written to the ledger. He is told.
    """

    def send(row):
        from core.pending_actions.hands import guarded
        from .agent_ask import managed_claude_code
        svc = _asks()
        root = getattr(svc, "root", None) if svc is not None else None

        def ask(pending):
            if svc is None:
                return None
            who = {"Claude Code": "claude-code", "Codex": "codex", "Grok": "grok"}.get(pending.get("addressee") or "")
            if who is None:
                return None
            made = svc.ask({"id": pending.get("conversation")}, {"text": pending.get("text") or ""}, pending["id"], [who])
            first = made[0] if made else {}
            if first.get("ok") and first.get("request_id"):
                return first["request_id"]
            return None

        return guarded(row, ask=ask, managed=managed_claude_code(root))         # #780: the Mac's lease or the portal's mirror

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
    from core.pending_actions.hands import claude_code_name
    return claude_code_name(root)


def list_pending(cid):
    store = _store()
    if store is None:
        return _json({"items": [], "count": 0, "available": False})
    from core.pending_actions.hands import DESKTOP, MANAGED, present_pending, show_held
    svc = _asks()
    root = getattr(svc, "root", None) if svc is not None else None
    rows = store.pending(cid)
    items = present_pending(rows, root)
    # #780: in the portal the Mac's lease is not visible, so present_pending names the desktop session; #778's mirror
    # says when the managed helper holds Claude Code, and the row then says what it cannot do.
    if any(item.get("receiver") == DESKTOP for item in items):
        from .agent_ask import managed_claude_code
        if managed_claude_code(root):
            texts = {row.get("id"): row.get("text") or "" for row in rows}
            for item in items:
                if item.get("receiver") == DESKTOP:
                    item["receiver"] = MANAGED
                    held = show_held(texts.get(item.get("id"), ""), MANAGED)
                    if held:
                        item["held"] = held
    return _json({"items": items, "count": len(items), "available": True})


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
