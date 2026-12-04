"""Chat approval for Chief of Staff's pending actions. Her runtime does not read this folder.

She has no agent-ask front door. A platform send stays approved until a sender is
given, and it is not marked sent without a receipt. A draft runs when her runtime
is free.
"""
from __future__ import annotations

from flask import jsonify, request

from core.pending_actions import flow
from core.pending_actions.roots import cos_store


def _json(body, status=200):
    response = jsonify(body)
    response.status_code = status
    response.headers["Cache-Control"] = "no-store"
    return response


def ledger_root():
    """She does not read the guild ledger. None names neither Claude Code."""
    return None


def platform_hold():
    """She does not deliver a platform message.

    The same guard as Master Craftsman's door refuses a task the managed helper
    cannot do, when this process can see that lease. It cannot, so nothing is
    marked sent.
    """
    from core.pending_actions.hands import guarded, managed_helper
    return lambda row: guarded(row, ask=None, managed=managed_helper(ledger_root()))


def register(app) -> None:
    @app.route("/ui/pending", methods=["GET"])
    def ui_pending_list():
        store = cos_store()
        cid = request.args.get("conversation_id") or ""
        if store is None or not cid:
            return _json({"items": [], "count": 0, "available": False})
        from core.pending_actions.hands import present_pending
        items = present_pending(store.pending(cid), ledger_root())
        return _json({"items": items, "count": len(items), "available": True})

    @app.route("/ui/pending/<action_id>", methods=["GET"])
    def ui_pending_get(action_id):
        store = cos_store()
        cid = request.args.get("conversation_id") or ""
        if store is None or not cid:
            return _json({"error": "unavailable"}, 503)
        shown = flow.read_action(store, cid, action_id)
        if shown is None:
            return _json({"error": "gone", "spoken": flow.GONE_LINE}, 404)
        return _json(shown)

    @app.route("/ui/pending/reply", methods=["POST"])
    def ui_pending_reply():
        store = cos_store()
        body = request.get_json(silent=True) or {}
        cid = str(body.get("conversation_id") or "")
        text = body.get("text") if isinstance(body.get("text"), str) else ""
        if store is None or not cid:
            return _json({"handled": False, "available": False})
        result = flow.take_reply(store, conversation=cid, text=text,
                                 is_latest=flow.owner_latest(store, cid),
                                 owner="owner", sender=platform_hold(), source="chat")
        return _json(result)

    @app.post("/ui/pending/<action_id>/approve")
    def ui_pending_approve(action_id):
        store = cos_store()
        body = request.get_json(silent=True) or {}
        cid = str(body.get("conversation_id") or "")
        if store is None or not cid:
            return _json({"handled": False, "available": False}, 503)
        expected = body.get("text_hash") if isinstance(body.get("text_hash"), str) else None
        return _json(flow.approve(store, cid, action_id, sender=platform_hold(), expected_hash=expected))

    @app.post("/ui/pending/<action_id>/drop")
    def ui_pending_drop(action_id):
        store = cos_store()
        body = request.get_json(silent=True) or {}
        cid = str(body.get("conversation_id") or "")
        if store is None or not cid:
            return _json({"handled": False, "available": False}, 503)
        return _json(flow.drop(store, cid, action_id))

    @app.post("/ui/pending/<action_id>/edit")
    def ui_pending_edit(action_id):
        store = cos_store()
        body = request.get_json(silent=True) or {}
        cid = str(body.get("conversation_id") or "")
        text = body.get("text") if isinstance(body.get("text"), str) else ""
        if store is None or not cid:
            return _json({"handled": False, "available": False}, 503)
        row = store.get(cid, action_id)
        if row is None or row.get("state") != "pending":
            return _json({"handled": True, "outcome": "gone", "spoken": flow.GONE_LINE})
        if len(store.pending(cid)) == 1:
            return _json(flow.change(store, cid, text, owner="owner", source="chat"))
        from core.pending_actions.classify import classify
        reading = classify(text)
        if reading is not None and reading.kind == "empty":
            return _json({"handled": True, "outcome": "empty", "spoken": flow.EMPTY_LINE})
        store.drop(cid, action_id)
        saved = store.save(conversation=cid, owner="owner", kind=row.get("kind") or "send", text=text,
                           addressee=row.get("addressee"), source="chat")
        from core.pending_actions.store import present
        return _json({"handled": True, "outcome": "saved", "replaced": action_id,
                      "action": present(saved, full=True), "spoken": flow.SAVED_LINE})
