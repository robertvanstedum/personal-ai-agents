"""What the shared ⋯ menu shows for one partner (core/founders_ui/static/partner-menu.js), the same for MC and CoS.

Both hosts answer ``GET …/partner-settings`` with ``menu_view`` and ``POST`` through ``choose``; only the owner guard,
the write guard and where the conversation's selection lives differ between them. The model rows come from the same
resolution a turn uses (picker.owner_conversation, next_route): specs/model-selector-2026-12-30.md.
"""
from __future__ import annotations

from core.partner_settings import PartnerSettings

from . import conversation_role, next_route, routes_enabled
from .last_answer import line, served_line
from .picker import (check_choice, default_view, effective_voice, model_options, model_view, owner_conversation,
                     partner_default, route_for, voice_options)


class VoiceUnavailable(ValueError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def menu_view(catalogue: dict | None, agent: str, setting: dict, last_turn: dict | None = None,
              selection: dict | None = None) -> dict:
    """``catalogue`` None: this host runs without routes; the Voice choice is still the owner's, the Model line is empty.
    ``selection`` is the named conversation's stored selection ({} when it has none yet). None means there is no
    conversation to choose for: the default model is shown and nothing can be chosen. ``partner_default`` in the answer is
    the owner's own default for this partner (picker.default_view), None where nothing can be chosen."""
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
