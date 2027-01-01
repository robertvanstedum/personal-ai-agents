"""The page's view of the canonical CoS history: list, reload, start a conversation, and the selection
(spec v0.3 section 4.19; the U6 page is Codex's lane and builds on these).

Served by the CoS backend under /ui/history/, behind the portal's proxy like every other /ui route. Nothing here calls a
model. Lists and reloads are paginated. The selected conversation is held server-side per owner and device, so
tabbing to MC and back reopens the same conversation with its text.
"""
from __future__ import annotations

import os
from typing import Callable

from flask import Blueprint, jsonify, request

from domains.cos.history import History, HistoryRefused

_STATUS = {"conversation_not_found": 404, "identity_required": 401}


def create_blueprint(history: History, *, resolve_owner: Callable, stop_turn=None, is_uat: Callable | None = None,
                     opened: Callable | None = None) -> Blueprint:
    """``is_uat()``: whether this request is the staging UAT session's signed write (owner_assertion.verified_uat).
    Never read from the body or a header. ``opened()``: the owner opened the chat or came back to it; the page reads the
    list then and does not poll it (cos-history-ui.js, refreshList)."""
    bp = Blueprint("cos_history", __name__)

    def refused(exc: HistoryRefused):
        return jsonify({"error": exc.code}), _STATUS.get(exc.code, 400)

    def unavailable():
        return jsonify({"error": "history_unavailable"}), 503

    @bp.post("/ui/history/conversations/<conversation_id>/turns/<turn_id>/stop")
    def stop(conversation_id, turn_id):
        if resolve_owner(request) is None:
            return refused(HistoryRefused("identity_required"))
        if stop_turn is None:
            return jsonify({"error": "stop_unavailable"}), 503
        try:
            def fence():
                stop_turn(turn_id)
                from domains.cos import send_now
                partial = send_now.partial_for(conversation_id, turn_id)
                return send_now.stop_marker(partial) if partial else None
            turn = history.stop(conversation_id, turn_id, fence)
        except HistoryRefused as exc:
            return refused(exc)
        except (OSError, RuntimeError):
            return unavailable()
        return jsonify({"turn": turn, "stop_requested": turn.get("failure_code") == "owner_stop"})

    def as_int(name: str, default: int | None) -> int | None:
        value = request.args.get(name, "")
        return int(value) if value.isdigit() else default

    def assurance_principal():
        from domains.cos.owner_assertion import verified_assurance
        return verified_assurance()

    def worker_run():
        from domains.cos.owner_assertion import verified_assurance_run
        return verified_assurance_run()

    def worker_may_see(conversation_id):
        principal = assurance_principal()
        from domains.cos.assurance_chats import label_of, owned_by
        if principal is None:
            return label_of(history.root, conversation_id) is None
        run = worker_run()
        if run is None:
            return False
        return owned_by(history.root, conversation_id, principal, run)

    @bp.get("/ui/history/conversations")
    def conversations():
        owner = resolve_owner(request)
        if opened is not None and owner is not None:
            opened()
        principal = assurance_principal()
        if principal is not None:
            run = worker_run()
            if run is None:
                return refused(HistoryRefused("identity_required"))
            from domains.cos.assurance_chats import run_ids
            items = []
            try:
                for cid in run_ids(history.root, principal, run):
                    doc = history.conversation(cid)
                    if doc is not None:
                        items.append(doc)
            except OSError:
                return unavailable()
            return jsonify({"items": items, "next": None})
        try:
            page = history.conversations(limit=as_int("limit", 50), cursor=request.args.get("cursor"),
                                         activity_owner=owner)
        except OSError:
            return unavailable()
        from domains.cos.assurance_chats import labelled_ids
        hidden = labelled_ids(history.root)
        page = dict(page)
        page["items"] = [row for row in page.get("items") or [] if row.get("conversation_id") not in hidden]
        return jsonify(page)

    @bp.post("/ui/history/conversations")
    def create():
        if resolve_owner(request) is None:
            return refused(HistoryRefused("identity_required"))
        body = request.get_json(silent=True) or {}
        principal = assurance_principal()
        run = worker_run() if principal is not None else None
        if principal is not None and run is None:
            return refused(HistoryRefused("identity_required"))
        try:
            doc = history.create(str(body.get("title") or ""), private=body.get("private") is True,
                                 uat=(is_uat is not None and is_uat() is True) or principal is not None)
            if principal is not None:
                from domains.cos.assurance_chats import mark
                mark(history.root, doc["conversation_id"], principal, run)
            if body.get("select") is True:
                history.select(resolve_owner(request), body.get("device"), doc["conversation_id"])
        except HistoryRefused as exc:
            return refused(exc)
        except OSError:
            return unavailable()
        return jsonify(doc), 201

    @bp.get("/ui/history/conversations/<conversation_id>/turns")
    def turns(conversation_id: str):
        if not worker_may_see(conversation_id):
            return refused(HistoryRefused("conversation_not_found"))
        try:
            return jsonify(history.turns(conversation_id, before_seq=as_int("before_seq", None),
                                         limit=as_int("limit", 50)))
        except HistoryRefused as exc:
            return refused(exc)
        except OSError:
            return unavailable()

    @bp.get("/ui/history/selection")
    def selection():
        owner = resolve_owner(request)
        if owner is None:
            return refused(HistoryRefused("identity_required"))
        try:
            cid = history.selected(owner, request.args.get("device"))
            if cid and not worker_may_see(cid):
                cid = None
            return jsonify({"conversation_id": cid, "conversation": history.conversation(cid) if cid else None,
                            "voice_conversation_id": history.ensure_default()["conversation_id"]})
        except OSError:
            return unavailable()

    @bp.post("/ui/history/selection")
    def select():
        body = request.get_json(silent=True) or {}
        try:
            return jsonify(history.select(resolve_owner(request), body.get("device"),
                                          str(body.get("conversation_id") or "")))
        except HistoryRefused as exc:
            return refused(exc)
        except OSError:
            return unavailable()

    @bp.route("/ui/history/partner-settings", methods=["GET", "POST"])
    def partner_settings():
        """The shared ⋯ menu for CoS (core.model_routes.menu), the same shape as MC's: the owner's Voice, for every device
        and chat, his named voice and delivery for her calls, the model of the chat ``conversation`` names, and his default
        model for CoS. No name means the first chat, which the page leaves unnamed. A POST is one choice: ``voice`` with
        ``revision``, ``voice_name`` with ``provider`` and ``delivery`` (one or both) with ``voice_revision``, ``model`` with
        ``model_revision``, or ``default_model`` with ``default_model_revision``; a body that names a voice is a Voice change, and one that names
        both kinds of model is refused."""
        from core.model_routes import RouteRefused
        from core.model_routes.menu import (VoiceUnavailable, catalogue_or_none, choose, choose_default, choose_voice_name,
                                            menu_view, names_voice_choice)
        from core.partner_settings import DefaultModelConflict, SettingsConflict, VoiceChoiceConflict
        from core.realtime_voice.partner_voices import VoiceChoiceRefused
        from domains.cos import model_route
        owner = resolve_owner(request)
        if owner is None:
            return refused(HistoryRefused("identity_required"))
        store = model_route.settings(history)

        def chat(named):
            return named or history.ensure_default()["conversation_id"]

        def menu(setting, named):
            cid = chat(named)
            doc = history.conversation(cid) if isinstance(cid, str) else None
            stored = model_route.selection(history, cid) if doc else {}
            return menu_view(catalogue, "cos", setting, stored.get("last_turn"),
                             selection=stored if doc and not doc.get("read_only") else None, **voices())

        def voices():
            """Her pinned card for the named voices; {} (no such rows) when it cannot be read, as her calls then refuse."""
            from core.realtime_voice.voice_card import load_pinned
            from domains.cos.direct_voice import CARD_ROOT, fixed_voice
            try:
                card = load_pinned(CARD_ROOT)
            except (OSError, ValueError):
                return {}
            return {"card": card, "calls": fixed_voice(os.environ), "last_call": store.last_call(owner)}
        try:
            catalogue = catalogue_or_none()
            if request.method == "GET":
                return jsonify(menu(store.get(owner), request.args.get("conversation")))
            body = request.get_json(silent=True)
            if names_voice_choice(body):
                try:
                    saved = choose_voice_name(store, owner, "cos", body)
                except VoiceChoiceRefused as exc:
                    return jsonify({"error": exc.code, "message": exc.message}), 409
                except ValueError:
                    return jsonify({"error": "settings_request_invalid"}), 400
                return jsonify({"result": "voice_choice_saved", **menu(saved, body.get("conversation"))})
            if isinstance(body, dict) and "default_model" in body and "voice" not in body:
                model = body["default_model"]
                if ("model" in body or type(body.get("default_model_revision")) is not int
                        or not (model is None or isinstance(model, str))):
                    return jsonify({"error": "settings_request_invalid"}), 400
                if catalogue is None:
                    return jsonify({"error": "not_available", "message": "CoS has no model routes here. Nothing changed."}), 404
                saved = choose_default(store, owner, catalogue, "cos", model, body["default_model_revision"])
                return jsonify({"result": "default_model_selected", **menu(saved, body.get("conversation"))})
            if isinstance(body, dict) and "model" in body and "voice" not in body:
                model, cid = body["model"], chat(body.get("conversation"))
                if (type(body.get("model_revision")) is not int or not isinstance(cid, str)
                        or not (model is None or isinstance(model, str))):
                    return jsonify({"error": "settings_request_invalid"}), 400
                if catalogue is None:
                    return jsonify({"error": "not_available", "message": "This conversation has no model routes. Nothing changed."}), 404
                doc = history.conversation(cid)
                if doc is None:
                    return refused(HistoryRefused("conversation_not_found"))
                if doc.get("read_only"):
                    return refused(HistoryRefused("read_only"))
                model_route.choose(history, cid, model, body["model_revision"])
                return jsonify({"result": "model_selected", **menu(store.get(owner), cid)})
            if not isinstance(body, dict) or type(body.get("revision")) is not int:
                return jsonify({"error": "settings_request_invalid"}), 400
            saved = choose(store, owner, catalogue, "cos", body.get("voice"), body["revision"])
            return jsonify({"result": "voice_selected", **menu(saved, body.get("conversation"))})
        except RouteRefused as exc:
            return jsonify({"error": exc.code, "message": exc.message}), 409
        except model_route.ModelRevisionConflict as exc:
            return jsonify({"error": "model_changed", "revision": exc.revision,
                            "message": "The model changed on another device. Showing it now."}), 409
        except VoiceChoiceConflict as exc:
            return jsonify({"error": "voice_choice_changed", "revision": exc.revision,
                            "message": "The voice name or delivery changed on another device. Showing it now."}), 409
        except DefaultModelConflict as exc:
            return jsonify({"error": "default_model_changed", "revision": exc.revision,
                            "message": "The default model changed on another device. Showing it now."}), 409
        except VoiceUnavailable as exc:
            return jsonify({"error": "voice_unavailable", "message": exc.message}), 409
        except SettingsConflict as exc:
            return jsonify({"error": "settings_changed", "revision": exc.revision,
                            "message": "The voice changed on another device. Reload to see it."}), 409
        except (OSError, ValueError):
            return unavailable()

    @bp.route("/ui/history/preferences", methods=["GET", "POST"])
    def preferences():
        import hashlib
        from core import durable_files as fsio
        owner = resolve_owner(request)
        if owner is None:
            return refused(HistoryRefused("identity_required"))
        body = request.get_json(silent=True) if request.method == "POST" else request.args
        if not isinstance(body, dict) and request.method == "POST":
            return jsonify({"error": "json_object_required"}), 400
        device = str(body.get("device", "browser"))[:128]
        key = hashlib.sha256((str(owner) + ":" + device).encode()).hexdigest()
        path = history.root / "preferences" / (key + ".json")
        try:
            with history._locked():
                value = fsio.read_doc(path) or {"picture": "faded"}   # Review 06: the faint picture is the default
                if request.method == "POST":
                    if body.get("picture") not in ("shown", "faded", "hidden"):
                        return jsonify({"error": "invalid_picture"}), 400
                    value = {"picture": body["picture"]}
                    fsio.write_doc(path, value)
            return jsonify(value)
        except OSError:
            return unavailable()

    return bp
