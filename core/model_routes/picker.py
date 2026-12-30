"""Voice and Model (#661; specs/model-selector-2026-12-30.md): the owner picks a Voice, and the default Model is that
provider's one route. For one conversation he may choose another model from the menu; the Voice then stays as it is.

The Voice list is OpenAI and Grok. The default is the chosen Voice's model, plan first where a plan exists, with the
catalogue's declared one-step API failover behind it.

The Voice is stored per owner (core.partner_settings) and the default route is derived from it here, unless the owner made
a model his default for this partner (stored beside the Voice; ``partner_default``). A chosen model is
stored on its conversation, marked ``chosen``; nothing unmarked is ever read as a choice. A host's own catalogue may name its own mapping under ``voice_routes`` ({agent: {voice: route_id}}).
"""
from __future__ import annotations

import re

from . import (AVAILABLE, BILLING_WORDS, RouteRefused, check_selectable, conversation_role, next_route, route_of,
               selection_of)

VOICE_ROUTES = {"openai": "plan-openai-strong", "xai": "api-xai-strong"}
VOICE_LABELS = {"openai": "OpenAI", "xai": "Grok"}
DEFAULT_ORDER = ("openai", "xai")                  # plans first: OpenAI's plan route when this host offers it
PARTNER_WORDS = {"mc": "MC", "cos": "CoS"}
_FAMILY = re.compile(r"(?:plan|api|minimoi)-(openai|anthropic|xai)-")


def family(route: dict | None) -> str | None:
    """The model family a route serves: openai, anthropic or xai; None for a gateway role (its chain decides)."""
    if not route:
        return None
    if route.get("provider") in ("openai", "anthropic"):
        return route["provider"]
    match = _FAMILY.match(str(route.get("model") or "")) or _FAMILY.match(str(route.get("route_id") or ""))
    return match.group(1) if match else None


def route_id_for(catalogue: dict, agent: str, voice: str) -> str | None:
    mapping = ((catalogue.get("voice_routes") or {}).get(agent) or {})
    return mapping.get(voice) or VOICE_ROUTES.get(voice)


def route_for(catalogue: dict, agent: str, voice: str | None) -> dict | None:
    """The voice's route when this host offers it to this agent as available, else None."""
    if voice not in VOICE_ROUTES:
        return None
    route = route_of(catalogue, route_id_for(catalogue, agent, voice))
    if route is None or (route.get("offered") or {}).get(agent) != AVAILABLE:
        return None
    return route


def voice_options(catalogue: dict, agent: str) -> list[dict]:
    out = []
    for voice in DEFAULT_ORDER:
        route = route_for(catalogue, agent, voice)
        out.append({"provider": voice, "label": VOICE_LABELS[voice], "available": route is not None,
                    "reason": None if route else f"{VOICE_LABELS[voice]} model not set up for {PARTNER_WORDS.get(agent, agent)} here"})
    return out


def effective_voice(catalogue: dict, agent: str, saved: str | None) -> str | None:
    """The saved voice when its route is offered here; else the first offered one, plan first; None when neither is."""
    if saved in VOICE_ROUTES and route_for(catalogue, agent, saved) is not None:
        return saved
    return next((v for v in DEFAULT_ORDER if route_for(catalogue, agent, v) is not None), None)


def model_label(route: dict) -> str:
    """The route's name without its billing suffix, which the menu shows apart."""
    return re.sub(r"\s*\((?:API|pay per use)\)\s*$", "", route["label"])


def model_view(route: dict | None) -> dict | None:
    if route is None:
        return None
    label, billing = model_label(route), BILLING_WORDS[route["billing_mode"]]
    return {"route_id": route["route_id"], "label": label, "billing_label": billing, "text": f"{label} · {billing}"}


def chosen_route_id(selection: dict | None) -> str | None:
    """The model the owner chose in the menu for this conversation, or None. A route_id without the ``chosen`` marker was
    left by a picker removed in November 2026; reading it would silently move old conversations."""
    selection = selection or {}
    route_id = selection.get("route_id")
    return route_id if selection.get("chosen") is True and isinstance(route_id, str) and route_id else None


def with_choice(selection: dict, route_id: str | None, at: str) -> dict:
    """The selection after the owner's choice, one revision on, its evidence kept. None goes back to the default: no route
    and no marker remain. Both partners' stores write through here, after checking the revision under their own lock."""
    kept = {k: v for k, v in selection.items() if k not in ("route_id", "chosen", "chosen_at", "selected_at", "cleared_at")}
    kept["revision"] = int(selection.get("revision") or 0) + 1
    return {**kept, "cleared_at": at} if route_id is None else {**kept, "route_id": route_id, "chosen": True, "chosen_at": at}


def partner_default(catalogue: dict, agent: str, saved_model: str | None) -> dict | None:
    """The route of the owner's saved default for this partner, or None when he has none or it can no longer be chosen here
    (``check_choice``). Ignored, not refused: he chose it for chats in general, so a withdrawn model must not stop
    every chat with this partner. The menu says that it is ignored."""
    if not saved_model:
        return None
    try:
        check_choice(catalogue, agent, saved_model)
    except RouteRefused:
        return None
    return route_of(catalogue, saved_model)


def owner_conversation(conv: dict | None, agent: str, saved_voice: str | None, catalogue: dict,
                       saved_model: str | None = None) -> dict | None:
    """The conversation as a turn, and the menu, should read it. The owner's marked choice stands, even when it is no longer
    available (the turn then refuses; it never moves to another model). Otherwise the selection becomes his own default for
    this partner (``saved_model``, while ``partner_default`` accepts it), else his Voice's route,
    or the role's default where no Voice route is offered here; its evidence is kept. The stored conversation is not
    touched. Unchanged where the role is not selectable: ``snapshot`` reads no selection there."""
    role = catalogue["roles"].get(conversation_role(agent)) or {}
    if not role.get("selectable") or chosen_route_id(selection_of(conv, agent)):
        return conv
    own = partner_default(catalogue, agent, saved_model)
    voice = effective_voice(catalogue, agent, saved_voice)
    base = dict(conv or {})
    routes = dict(base.get("routes") or {})
    kept = {k: v for k, v in (routes.get(agent) or {}).items() if k != "route_id"}
    if own is not None:
        kept["route_id"] = own["route_id"]
    elif voice is not None:
        kept["route_id"] = route_for(catalogue, agent, voice)["route_id"]
    routes[agent] = kept
    base["routes"] = routes
    return base


def _choices(catalogue: dict, agent: str) -> list[dict]:
    """The routes the owner may be shown for this agent's conversations, available or not. Left out: a route that does not
    set the runtime's model (choosing it would change nothing), and the role's deep and light routes, which are the
    automatic effort of the quick one, not another model."""
    role = catalogue["roles"].get(conversation_role(agent)) or {}
    if not role.get("selectable"):
        return []
    pair = role.get("depth_routes") or {}
    effort = {pair.get("deep"), pair.get("light")} - {pair.get("quick"), None}
    return [r for r in catalogue["routes"] if agent in (r.get("offered") or {}) and r.get("runtime_override", True)
            and r["route_id"] not in effort]


def check_choice(catalogue: dict, agent: str, route_id: str | None) -> None:
    """Refuses (RouteRefused) a model the owner cannot choose for this agent's conversations. None, the default, is always
    allowed where the role is selectable, so a conversation on a withdrawn model can always be brought back."""
    if not (catalogue["roles"].get(conversation_role(agent)) or {}).get("selectable"):
        raise RouteRefused("route_not_selectable", "The model of this conversation is fixed. Nothing changed.")
    if route_id is None:
        return
    if route_id not in {r["route_id"] for r in _choices(catalogue, agent)}:
        raise RouteRefused("route_unknown", "That model is not offered for this conversation. Nothing changed.")
    try:
        check_selectable(catalogue, agent, route_id)
    except RouteRefused as exc:
        raise RouteRefused(exc.code, f"That model is not available: {exc.message}. Nothing changed.") from exc


def _use_words(route: dict) -> str:
    """A model with its billing, in the words that say what a default costs. No price is held anywhere; none is implied."""
    shown = model_view(route)
    return f"{shown['label']} · Plan" if route["billing_mode"] == "subscription" \
        else f"{shown['label']}, billed per use ({shown['billing_label']}), rate not recorded"


def default_view(catalogue: dict, agent: str, saved_voice: str | None, saved_model: str | None, revision: int) -> dict | None:
    """What the menu says about the owner's own default for this partner. ``id`` is what is saved, ``in_use`` whether turns
    use it, ``note`` why not, ``standard`` what going back means and how it is billed. None where the role is not selectable."""
    role_name = conversation_role(agent)
    if not (catalogue["roles"].get(role_name) or {}).get("selectable"):
        return None
    standard = next_route(catalogue, role_name, owner_conversation(None, agent, saved_voice, catalogue))
    in_use = partner_default(catalogue, agent, saved_model) is not None
    note = ""
    if saved_model and not in_use:
        route = route_of(catalogue, saved_model)
        name = model_label(route) if route else "a model no longer in this host's list"
        offered = ((route or {}).get("offered") or {}).get(agent)
        why = f" ({offered})" if route and offered and offered != AVAILABLE else ""
        note = f"Your default, {name}, cannot be used here{why}. The standard default is used."
    return {"id": saved_model or None, "revision": revision, "in_use": in_use, "note": note,
            "partner_label": PARTNER_WORDS.get(agent, agent), "standard": f"Standard default: {_use_words(standard)}."}


def _option(catalogue: dict, agent: str, route: dict, **more) -> dict:
    shown = model_view(route)
    offered = (route.get("offered") or {}).get(agent)
    available = offered == AVAILABLE
    target = route_of(catalogue, route.get("failover"))
    behind = None
    if target is not None:
        behind = {k: model_view(target)[k] for k in ("label", "billing_label")}
    words = []
    if not available:
        words.append(f"Not available: {offered or 'no longer offered here'}.")
    words.append("Billing: Plan." if route["billing_mode"] == "subscription"
                 else f"Billing: {shown['billing_label']}, rate not recorded.")      # no price is held anywhere; none is implied
    if behind:
        words.append(f"If unavailable, falls back to {behind['label']} ({behind['billing_label']}).")
    return {"id": route["route_id"], "label": shown["label"], "billing_label": shown["billing_label"], "text": shown["text"],
            "available": available, "reason": None if available else offered or "no longer offered here",
            "failover": behind, "detail": " ".join(words), "selected": False, "is_default": False,
            "as_default": f"For all {PARTNER_WORDS.get(agent, agent)} chats without their own model: {_use_words(route)}.", **more}


def model_options(catalogue: dict, agent: str, saved_voice: str | None, selection: dict | None,
                  saved_model: str | None = None) -> list[dict]:
    """The model menu's rows, first the default (``id`` None), the model it means now and whether the owner set it. Exactly one row is selected, and it
    is the model ``owner_conversation`` gives the next turn: a chosen model that was withdrawn or is no longer listed
    keeps its own row, so the menu never shows something else. Empty where the role is not selectable."""
    choices = _choices(catalogue, agent)
    role_name = conversation_role(agent)
    if not (catalogue["roles"].get(role_name) or {}).get("selectable"):
        return []
    chosen = chosen_route_id(selection)
    default = next_route(catalogue, role_name, owner_conversation(None, agent, saved_voice, catalogue, saved_model))
    first = _option(catalogue, agent, default, id=None, selected=chosen is None, is_default=True)
    own = " (your default for this partner)" if partner_default(catalogue, agent, saved_model) else ""
    first["text"] = f"Default: {first['text']}{own}"

    def rank(route):
        return (route["route_id"] != chosen, route["route_id"] != default["route_id"],
                route["offered"][agent] != AVAILABLE)
    best = {}
    for route in choices:                               # two routes the owner cannot tell apart show once
        key = model_view(route)["text"]
        if key not in best or rank(route) < rank(best[key]):
            best[key] = route
    rows = [_option(catalogue, agent, r, selected=r["route_id"] == chosen, is_default=r["route_id"] == default["route_id"])
            for r in choices if best[model_view(r)["text"]] is r]
    if chosen and not any(row["selected"] for row in rows):
        route = route_of(catalogue, chosen)
        if route is not None:
            rows.append(_option(catalogue, agent, route, selected=True))
        else:
            rows.append({"id": chosen, "label": "A model no longer here", "billing_label": None,
                         "text": "A model no longer here", "available": False, "reason": "no longer in this host's list",
                         "failover": None, "detail": "Not available: no longer in this host's list.", "selected": True,
                         "is_default": False, "as_default": ""})
    return [first, *rows]
