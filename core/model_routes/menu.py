"""What the shared ⋯ menu shows for one partner (core/founders_ui/static/partner-menu.js), the same for MC and CoS.

Both hosts answer ``GET …/partner-settings`` with ``menu_view`` and ``POST`` through ``choose``; only the owner guard,
the write guard and where the conversation's selection lives differ between them. The model rows come from the same
resolution a turn uses (picker.owner_conversation, next_route): specs/model-selector-2026-12-30.md.
"""
from __future__ import annotations

from core.partner_settings import KEEP, PartnerSettings

from . import conversation_role, next_route, routes_enabled
from .last_answer import line, served_line
from .picker import (check_choice, default_view, effective_voice, model_options, model_view, owner_conversation,
                     partner_default, route_for, voice_options)


class VoiceUnavailable(ValueError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def menu_view(catalogue: dict | None, agent: str, setting: dict, last_turn: dict | None = None,
              selection: dict | None = None, *, card: dict | None = None, calls: str = "", call_provider: str | None = None,
              last_call: dict | None = None) -> dict:
    """``catalogue`` None: this host runs without routes; the Voice choice is still the owner's, the Model line is empty.
    ``selection`` is the named conversation's stored selection ({} when it has none yet). None means there is no
    conversation to choose for: the default model is shown and nothing can be chosen. ``partner_default`` in the answer is
    the owner's own default for this partner (picker.default_view), None where nothing can be chosen.
    ``card`` is the partner's pinned voice card (voice_card.load_pinned); without it no named voice is offered.
    ``call_provider``: the only provider this host's calls run on (MC's walk), whose names are then the ones to show; None: the
    Voice's own. ``calls`` and ``last_call``: partner_voices.menu and partner_voices.call_line."""
    view = _menu_view(catalogue, agent, setting, last_turn, selection)
    if card is not None:
        from core.realtime_voice import partner_voices
        provider = call_provider or view["voice"]["selected"]
        view["voice_choice"] = partner_voices.menu(card, setting, agent, provider, calls) if provider else None
        view["last_call"] = {"text": partner_voices.call_line(last_call), "at": (last_call or {}).get("at")}
    return view


def _menu_view(catalogue: dict | None, agent: str, setting: dict, last_turn: dict | None, selection: dict | None) -> dict:
    if catalogue is None:
        voice = setting.get("voice") or "openai"
        return {"partner": agent, "revision": setting.get("revision", 0), "routes": False,
                "voice": {"selected": voice, "options": [{"provider": p, "label": l, "available": True, "reason": None}
                                                          for p, l in (("openai", "OpenAI"), ("xai", "Grok"))]},
                "model": None, "model_options": [], "model_revision": 0, "partner_default": None, "last_answer": "", "last_served": ""}
    voice = effective_voice(catalogue, agent, setting.get("voice"))
    conv = owner_conversation({"routes": {agent: selection or {}}}, agent, setting.get("voice"), catalogue,
                              setting.get("model"))
    stored = selection or {}
    # The model menu was used here, or the owner's own default serves here; other chats stay as quiet as before.
    used = "chosen" in stored or "cleared_at" in stored or partner_default(catalogue, agent, setting.get("model")) is not None
    return {"partner": agent, "revision": setting.get("revision", 0), "routes": True,
            "voice": {"selected": voice, "options": voice_options(catalogue, agent)},
            "model": model_view(next_route(catalogue, conversation_role(agent), conv)),
            "model_options": [] if selection is None else model_options(
                catalogue, agent, setting.get("voice"), selection, setting.get("model")),
            "partner_default": None if selection is None else default_view(
                catalogue, agent, setting.get("voice"), setting.get("model"), int(setting.get("model_revision") or 0)),
            "model_revision": int(stored.get("revision") or 0),
            "last_answer": line(catalogue, last_turn),
            "last_served": served_line(catalogue, last_turn) if used else ""}


def choose(store: PartnerSettings, owner: str, catalogue: dict | None, agent: str, voice, revision) -> dict:
    """Save the owner's Voice. Refused (VoiceUnavailable) when its model is not offered to this partner here;
    a stale revision raises core.partner_settings.SettingsConflict."""
    if voice not in ("openai", "xai"):
        raise VoiceUnavailable("Choose OpenAI or Grok.")
    if catalogue is not None and route_for(catalogue, agent, voice) is None:
        option = next(o for o in voice_options(catalogue, agent) if o["provider"] == voice)
        raise VoiceUnavailable(option["reason"])
    return store.set_voice(owner, voice, revision)


def choose_voice_name(store: PartnerSettings, owner: str, agent: str, body: dict) -> dict:
    """Save the owner's named voice for one provider (``voice_name`` with ``provider``), his ``delivery``, or both; null goes
    back to the voice card's. Reads no catalogue and changes no model, here or in any conversation, and not the Voice. Raises
    ValueError for the wrong shape, partner_voices.VoiceChoiceRefused (a ValueError: catch it first) for a choice that is not
    offered, and core.partner_settings.VoiceChoiceConflict for a stale ``voice_revision``; nothing is then saved."""
    from core.realtime_voice.partner_voices import CARD_DELIVERY, check_delivery, check_name
    revision, name, delivery = body.get("voice_revision"), KEEP, KEEP
    if type(revision) is not int or "model" in body or "default_model" in body:
        raise ValueError("one voice change at a time, with the revision the page saw")
    if "voice_name" in body:
        provider, chosen = body.get("provider"), body["voice_name"]
        if not isinstance(provider, str) or not (chosen is None or isinstance(chosen, str)):
            raise ValueError("a named voice needs its provider")
        check_name(agent, provider, chosen)
        name = (provider, chosen)
    if "delivery" in body:
        delivery = body["delivery"]
        if not (delivery is None or isinstance(delivery, str)):
            raise ValueError("a delivery is an id")
        check_delivery(delivery)
        delivery = None if delivery == CARD_DELIVERY else delivery
    return store.set_voice_choice(owner, revision, name=name, delivery=delivery)


def names_voice_choice(body) -> bool:
    """Whether a settings body is a named-voice or delivery change. One that names ``voice`` is a Voice change, as ever."""
    return isinstance(body, dict) and "voice" not in body and ("voice_name" in body or "delivery" in body)


def choose_default(store: PartnerSettings, owner: str, catalogue: dict, agent: str, route_id: str | None, revision: int) -> dict:
    """Save the owner's default model for this partner; None goes back to the standard default. Refuses (RouteRefused) a
    model he could not choose for a conversation here; a stale revision raises core.partner_settings.DefaultModelConflict.
    Never changes the Voice, a conversation's own choice or the other partner."""
    check_choice(catalogue, agent, route_id)
    return store.set_model(owner, route_id, revision)


def catalogue_or_none():
    """The host's catalogue where routes are on, else None. A broken catalogue raises (OSError/ValueError), as turns do."""
    if not routes_enabled():
        return None
    from . import load_catalogue
    return load_catalogue()


def bound_voice(store: PartnerSettings | None, owner, agent: str) -> str | None:
    """The voice a call for this owner is minted on: the menu's selected voice (the saved one, or the plan-first default
    where routes are on), so the call runs on the Voice the menu shows. What a call hands to the
    partner is a turn of its conversation, and takes that conversation's model. None: no store, or nothing to bind."""
    if store is None or not owner:
        return None
    saved = store.get(owner)["voice"]
    catalogue = catalogue_or_none()
    if catalogue is None:
        return saved
    from .picker import effective_voice
    return effective_voice(catalogue, agent, saved)
