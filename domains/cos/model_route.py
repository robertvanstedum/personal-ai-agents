"""CoS's model route: the same catalogue, tiers and rules as Master Craftsman (core/model_routes).

A host opts in by naming its catalogue. Elsewhere nothing changes: no route, no header, the runtime's default. The route
is the model the owner chose for this chat, else his own default for CoS, else his Voice's model (core.model_routes.picker). The per-chat file beside
CoS's conversation (its conversation file is written once, with a closed schema) keeps that choice and the evidence: the
last turn's receipt and the notice candidates (specs/model-selector-2026-12-30.md).
It is fixed when a turn starts, a later change is the next turn's, and a route that cannot serve refuses that turn.
Only the owner's typed and spoken turns read it. Telegram, the MC lane and meetings take the runtime's default, which is the same A."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from core import durable_files as fsio
from core.model_routes import RouteRefused, conversation_role, load_catalogue, routes_enabled, served_receipt
from core.model_routes.depth import for_owner_turn
from core.model_routes.picker import check_choice, owner_conversation, with_choice
from core.partner_settings import PartnerSettings, root_for

AGENT = "cos"
ROLE = conversation_role(AGENT)


class ModelRevisionConflict(Exception):
    """The page chose from an out-of-date menu; nothing was written."""

    def __init__(self, revision: int):
        super().__init__("model choice revision conflict")
        self.revision = revision


def enabled() -> bool:
    return routes_enabled()


def _path(history, conversation_id: str):
    return history.root / "routes" / (hashlib.sha256(conversation_id.encode()).hexdigest() + ".json")


def _selection(history, conversation_id: str) -> dict:
    return fsio.read_doc(_path(history, conversation_id)) or {}


def _catalogue() -> dict:
    try:
        return load_catalogue()
    except (OSError, ValueError) as exc:
        raise RouteRefused("route_unavailable", "The model routes could not be read. Nothing was sent.") from exc


def _request_owner():
    """The signed-in owner of this request (the portal's forwarded identity), or None outside a request."""
    from flask import has_request_context, request
    if not has_request_context():
        return None
    from core.identity import resolve_user_id
    return resolve_user_id(request)


def settings(history) -> PartnerSettings:
    """The owner's Voice and default model for CoS (core.partner_settings), kept beside her history."""
    return PartnerSettings(root_for(history.root), AGENT)


def owner_setting(history, owner) -> dict:
    """The owner's saved Voice and default model for CoS; {} (the standard default) when none is saved or readable."""
    if history is None or not owner:
        return {}
    try:
        return settings(history).get(owner)
    except OSError:
        import logging
        logging.getLogger("cos_routes").warning("cos voice and model settings unreadable; the standard default applies")
        return {}


def for_turn(history, conversation_id: str, owner_text: str = "", attached: bool | None = None, owner=None) -> dict | None:
    """This turn's route, or None where routes are off. Refuses (a ValueError) rather than substitutes. ``attached``
    False (known: no files) lets a short turn take a light route the host's catalogue pairs (#593). The route is the
    model chosen for this chat, else the owner's default for CoS, else his Voice's model; ``owner`` defaults to the request's owner."""
    if not enabled():
        return None
    with history._locked():
        selection = _selection(history, conversation_id)
    catalogue = _catalogue()
    setting = owner_setting(history, owner if owner is not None else _request_owner())
    conv = owner_conversation({"routes": {AGENT: selection}}, AGENT, setting.get("voice"), catalogue,
                              setting.get("model"))
    return for_owner_turn(catalogue, ROLE, conv, owner_text, attached=attached)


def selection(history, conversation_id: str) -> dict:
    """This chat's stored choice, revision and evidence; {} when it has none."""
    with history._locked():
        return _selection(history, conversation_id)


def choose(history, conversation_id: str, route_id: str | None, revision: int) -> dict:
    """The owner's model for this chat from its next turn; None goes back to the default. Refuses (RouteRefused) a model he
    cannot choose here, and a stale page (ModelRevisionConflict), writing nothing. The caller has checked that the chat
    exists and is his to write to."""
    check_choice(_catalogue(), AGENT, route_id)
    with history._locked():
        stored = _selection(history, conversation_id)
        if revision != int(stored.get("revision") or 0):
            raise ModelRevisionConflict(int(stored.get("revision") or 0))
        stored = with_choice(stored, route_id, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        fsio.write_doc(_path(history, conversation_id), stored)
    return stored


def _asked_before(history, conversation_id: str, turn_id: str | None, held_at: str | None):
    """() -> (the owner's message, the answer) of the turn directly before ``turn_id``, or None. ``held_at``: when this
    message was put in line; words written before the question was asked do not answer it."""
    def before():
        from domains.cos.history import _instant
        turns = history.all_turns(conversation_id)
        seq = (turns.get(turn_id) or {}).get("seq")
        last = next((t for t in turns.values() if seq is not None and t["seq"] == seq - 1), None)
        if last is None or last["status"] != "answered" or not last.get("answered_at"):
            return None
        if held_at and _instant(held_at) <= _instant(last["answered_at"]):
            return None
        return last["user_text"], last["reply_text"]
    return before


def by_asking(history, conversation_id: str, text: str, owner, *, turn_id: str | None = None, held_at: str | None = None,
              agreed: bool = False) -> dict | None:
    """Switch CoS's model by asking (core.model_routes.ask): this chat's, the owner's default for CoS, or both, with the
    menu's own check and writes. None for any other message and where routes are off. The caller has established that the
    words are the owner's own whole message, with no file, and that the chat is his to write to. ``turn_id`` is the message's
    own turn, so a typed yes can be read against the question directly before it; ``agreed``: he said yes to these words on a call."""
    from core.model_routes import ask
    from core.partner_settings import DefaultModelConflict
    shape = ask.shape(text) if enabled() and owner else None
    if shape is None or (shape == "answer" and not turn_id):
        return None
    try:
        catalogue, store = load_catalogue(), settings(history)
        setting, chosen = store.get(owner), selection(history, conversation_id)
        return ask.answer(
            text, catalogue, AGENT, agreed=agreed, before=_asked_before(history, conversation_id, turn_id, held_at) if turn_id else None,
            setting=setting, selection=chosen,
            set_conversation=lambda route_id: choose(history, conversation_id, route_id, int(chosen.get("revision") or 0)),
            set_default=lambda route_id: store.set_model(owner, route_id, int(setting.get("model_revision") or 0)))
    except (ModelRevisionConflict, DefaultModelConflict):
        return ask.not_done("conflict")
    except (OSError, ValueError):
        import logging
        logging.getLogger("cos_routes").exception("cos model by asking: could not be read or saved")
        return ask.not_done("unavailable") if shape == "request" else None


def last_turn(history, conversation_id: str | None) -> dict | None:
    if not conversation_id:
        return None
    with history._locked():
        return _selection(history, conversation_id).get("last_turn")


def runtime_model(route: dict | None) -> str | None:
    """The model to ask the runtime for. None: its default, for a route that does not override it."""
    if route is None or not route.get("runtime_override", True):
        return None
    return f"{route['provider']}/{route['model']}"


def record(history, conversation_id: str, route: dict, served: dict | None) -> None:
    """What a turn was sent on and what the runtime's record showed. A failure here never touches the turn."""
    try:
        with history._locked():
            selection = _selection(history, conversation_id)
            fsio.write_doc(_path(history, conversation_id), {**selection, "last_turn": served_receipt(route, served)})
    except Exception:       # evidence only
        import logging
        logging.getLogger("cos_routes").warning("cos route receipt not kept")


def notice_for_turn(history, conversation_id, turn_id, route):
    """Prepare before saving; only canonical history answers count as presented."""
    from core.model_routes.presentation import prepare

    def answer(reference):
        saved = history.turn(conversation_id, reference)
        return (saved.get("reply_text") if saved and saved.get("status") in ("answered", "recovered") else None)

    def notice(selected, line):
        try:
            with history._locked():
                selection = _selection(history, conversation_id)
                rows, show = prepare(selection.get("notice_candidates", []), turn_id, selected, line, answer)
                fsio.write_doc(_path(history, conversation_id), {**selection, "notice_candidates": rows})
            return show
        except Exception:
            return bool(line)

    if route:
        notice(route, "")
    return notice


def with_gateway_fallback(served: dict | None, receipt: dict | None) -> dict | None:
    """The runtime's record, plus the gateway's own receipt when the gateway served a later model in its role chain
    (#658: a gateway fallback is shown, never silent). Only the serving model and its position are copied."""
    position = (receipt or {}).get("fallback_position")
    if not isinstance(position, int) or isinstance(position, bool) or position <= 0:
        return served
    return {**(served or {}), "provider": receipt.get("served_provider") or (served or {}).get("provider"),
            "model": receipt.get("served_model") or (served or {}).get("model"), "fallback_position": position}
