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
    cannot do. The lease is on the Mac, so she knows it from #778's connection
    mirror, as he does (#780, twins). Nothing is marked sent either way.
    """
    from core.pending_actions.hands import guarded
    from core.supervision.managed import managed_claude_code
    return lambda row: guarded(row, ask=None, managed=managed_claude_code(ledger_root()))


def all_pending_view(store):
    """Every action of hers waiting for the owner, across all her conversations (#788): what the one waiting view
    needs, read-only. Raises core.owner_waiting.Unreadable when a file cannot be read: never a silent "nothing"."""
    from core import owner_waiting as ow
    rows = ow.saved_for_approval(store.root, source="cos_saved", partner="Chief of Staff", where=lambda c: c)
    return [{"id": r["ref"], "conversation": r["where"], "title": r["words"][:120], "created": r["since"],
             "label": r["kind"].split(": ", 1)[-1]} for r in rows]


def register(app) -> None:
    @app.route("/ui/pending-all", methods=["GET"])
    def ui_pending_all():
        """Read-only, for the portal's waiting view. The owner's forwarded tier, as every other read here."""
        if request.headers.get("X-Minimoi-User-Tier") != "owner":
            return _json({"error": "not_allowed"}, 403)
        store = cos_store()
        if store is None:
            return _json({"items": [], "available": False})
        from core import owner_waiting as ow
        try:
            items = all_pending_view(store)
        except ow.Unreadable as exc:
            return _json({"error": "unreadable", "reason": str(exc)}, 503)
        return _json({"items": items, "available": True})

    @app.route("/ui/pending", methods=["GET"])
    def ui_pending_list():
        store = cos_store()
        cid = request.args.get("conversation_id") or ""
        if store is None or not cid:
            return _json({"items": [], "count": 0, "available": False})
        from core.pending_actions.hands import present_pending
        from core.supervision.managed import managed_claude_code, name_the_helper
        rows = store.pending(cid)
        # #780: the same naming as Master Craftsman's saved rows, from the connection mirror (twins).
        items = name_the_helper(present_pending(rows, ledger_root()), rows, lambda: managed_claude_code(ledger_root()))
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
