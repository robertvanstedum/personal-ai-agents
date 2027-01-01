"""Switch a partner's model by asking: the owner's own message, carried out by the platform, the same for MC and CoS
(specs/partner-model-switch-and-fallback-2027-01-01.md, "Switch by asking"; issue 1076).

No model reads or decides this, so it works while the current model is down and a partner cannot claim a switch that did
not happen. The request must be the owner's WHOLE message. That is the protection against text he pastes: a request inside
anything longer, quoted or on several lines is not one. The hosts establish that the message is his own and carries no
file; this module sees only the words, and must not be given words from anywhere else.

The check and the stored choice are the menu's (picker.check_choice, picker.with_choice, menu.choose_default).
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from . import AVAILABLE, RouteRefused, conversation_role, family, load_catalogue, next_route, route_of, routes_enabled
from .picker import PARTNER_WORDS, _choices, check_choice, chosen_route_id, model_label, owner_conversation

MAX_CHARS = 160
_NOT_PLAIN = re.compile(r"[\n\r\"“”„«»`>|{}\[\]<=*#:;]")
_LEAD = (r"(?:(?:hey|hi|hello|ok|okay|please|now|alright|mc|cos|master craftsman|chief of staff)[,.!]?\s+)*"
         r"(?:(?:can|could|would|will)\s+you\s+|i(?:'d|\s+would)\s+like\s+you\s+to\s+|i\s+want\s+you\s+to\s+|let's\s+)?"
         r"(?:please\s+|just\s+)?")
_TAIL = re.compile(r"(?:,?\s+(?:please|thanks|thank you|now|for now|mc|cos))+$")
_MINE = r"(?:your|the|my)"
_DEFAULT_TAIL = re.compile(
    rf"(?P<both>,?\s+and\s+(?:make|set|keep)\s+(?:it|that|this)\s+(?:as\s+)?{_MINE}\s+default(?:\s+model)?)$"
    rf"|(?:\s+as\s+{_MINE}\s+default(?:\s+model)?|\s+by\s+default|\s+for\s+all\s+(?:{_MINE}\s+|our\s+)?(?:chats|conversations))$")
_HERE_TAIL = re.compile(r"\s+(?:for|in)\s+this\s+(?:chat|conversation)(?:\s+only)?$")
_OWN_MODEL = r"(?:your(?:\s+own)?\s+model|yourself)"
_BARE = re.compile(rf"(?:switch|change)\s+(?:{_OWN_MODEL}|models?)")
_SET_DEFAULT = re.compile(rf"(?:set|change|switch)\s+{_MINE}\s+default(?:\s+model)?(?:\s+back)?\s+to\s+(?P<name>.+)")
_MAKE_DEFAULT = re.compile(rf"(?:make|set)\s+(?P<name>.+?)\s+(?:as\s+)?(?P<whose>{_MINE})\s+default(?P<model>\s+model)?")
_SWITCH = re.compile(rf"(?:switch|change|move)(?:\s+(?P<own>{_OWN_MODEL})|\s+(?:the\s+model|this\s+(?:chat|conversation)))?"
                     r"(?:\s+(?:back|over))?\s+to\s+(?P<name>.+)|go\s+back\s+to\s+(?P<back>.+)")
_USE = re.compile(r"use\s+(?P<name>.+)")
_CURRENT = re.compile(r"(?:it|this|that|this\s+(?:one|model)|the\s+current\s+(?:one|model))")
# "The default" alone is said of settings of all kinds; only these are the partner's default model, or "switch to the default".
_ABOUT_MODEL = re.compile(r"\b(?:your|model|standard)\b")
_STANDARD = re.compile(rf"(?:{_MINE}\s+)?(?:(?:standard|normal|usual)\s+)?default(?:\s+(?:model|one))?|the\s+standard(?:\s+(?:one|model))?")

_ALIASES = {"openai": {"openai", "chatgpt", "gpt"}, "anthropic": {"anthropic", "claude"}, "xai": {"xai", "grok"}}
_BILLING = {"subscription": {"plan", "subscription"}, "metered_api": {"api", "paid"}}
_FILLER = {"the", "model", "version"}
_NUMBERS = {w: str(n) for n, w in enumerate(("zero one two three four five six seven eight nine").split())}
_POINT = re.compile(r"\b(\d+) point (\d+)\b")


@dataclass(frozen=True)
class Ask:
    """One request, as read. ``name``: the words for the model, CURRENT or STANDARD, or None when he named none."""
    name: str | None
    scope: str                          # "conversation", "default" or "both"
    verb: str                           # "switch", "use" or "default": how much the name must prove on its own
    own_model: bool = False             # he said "your model": certainly about a model, also when the name is unknown


CURRENT, STANDARD = "\0current", "\0standard"


def parse(text) -> Ask | None:
    """The request this whole message is, or None. Reads words only: whether the name is a model is ``recognised``'s to say."""
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        return None
    t = text.strip()
    if not t or _NOT_PLAIN.search(t):
        return None
    t = " ".join(t.replace("’", "'").casefold().split()).rstrip(" .!?")
    t = re.sub(rf"^{_LEAD}", "", t)
    t = _TAIL.sub("", t).rstrip(" ,.!?")
    if _BARE.fullmatch(t):
        return Ask(None, "conversation", "switch", True)
    found = _SET_DEFAULT.fullmatch(t)
    if found:
        return Ask(_named(found["name"]), "default", "default")
    scope = "conversation"
    tail = _DEFAULT_TAIL.search(t)
    if tail and not _MAKE_DEFAULT.fullmatch(t):
        scope, t = ("both" if tail["both"] else "default"), t[:tail.start()]
    else:
        made = _MAKE_DEFAULT.fullmatch(t)
        if made:
            name = _named(made["name"])
            # "Make it the default" is said of many things while building; only "your default" or "default model" is a model.
            if name == CURRENT and made["whose"] != "your" and not made["model"]:
                return None
            return None if name == STANDARD else Ask(name, "default", "default")
        t = _HERE_TAIL.sub("", t)
    found = _SWITCH.fullmatch(t)
    if found:
        name = _named(found["name"] or found["back"])
        loose = name == STANDARD and not t.startswith("switch") and not _ABOUT_MODEL.search(t)
        return None if name == CURRENT or loose else Ask(name, scope, "switch", bool(found["own"]))
    found = _USE.fullmatch(t)
    if found:
        name = _named(found["name"])
        loose = name == STANDARD and not _ABOUT_MODEL.search(t)
        return None if name == CURRENT or loose else Ask(name, scope, "use")
    return None


def _named(words: str) -> str:
    words = words.strip(" ,")
    return CURRENT if _CURRENT.fullmatch(words) else STANDARD if _STANDARD.fullmatch(words) else words


def _tokens(words: str) -> list[str]:
    """Words and version numbers alike in a label and in speech: "GPT-6", "gpt6" and "GPT six" are the same."""
    flat = re.sub(r"([a-z])(\d)", r"\1 \2", re.sub(r"[^a-z0-9.]+", " ", words.casefold()))
    flat = " ".join(_NUMBERS.get(w, w) for w in flat.split())
    return [w.strip(".") for w in _POINT.sub(r"\1.\2", flat).split() if w.strip(".")]


def _names_of(route: dict) -> set[str]:
    return set(_tokens(model_label(route))) | _ALIASES.get(family(route), set())


def _matching(catalogue: dict, agent: str, name: str) -> tuple[list[dict], bool]:
    """(the routes this name fits, whether its words are only model words). A name must hold a model's or a provider's own
    word: "plan B" and "4.6" name no model."""
    words = _tokens(name)
    asked = [w for i, w in enumerate(words) if w not in _FILLER and (w != "a" or i == len(words) - 1)]    # a last "a" is tier A
    choices = _choices(catalogue, agent)
    anchors = {w for r in choices for w in _names_of(r) if w.isalpha()}
    if not any(w in anchors for w in asked):
        return [], False
    side = {"a", "b", "c"} | {w for words in _BILLING.values() for w in words}
    fits = [r for r in choices if set(asked) <= (_names_of(r) | _BILLING[r["billing_mode"]]
                                                 | {catalogue["tiers"][r["tier"]]["letter"].casefold()})]
    return fits, all(w in anchors or w in side or not w.isalpha() for w in asked)


def recognised(text, catalogue: dict, agent: str) -> Ask | None:
    """The request when this message is one the platform answers, else None and the partner gets it as an ordinary message.
    Answering includes asking which model he means; it does not mean that something will change."""
    ask = parse(text)
    if ask is None or ask.name is None or ask.name in (CURRENT, STANDARD) or ask.own_model:
        return ask
    fits, only_model_words = _matching(catalogue, agent, ask.name)
    if ask.verb == "use":
        # "Use Claude" can mean the builder of that name: a bare provider word is not enough here.
        return ask if _one_of(fits, agent) is not None else None
    return ask if fits or only_model_words else None


def claims(text, agent: str) -> bool:
    """For a host's sort of waiting lines (MC's line_kind, CoS's _line_kind): whether the platform would answer this line.
    Where the catalogue cannot be read, the shape alone counts, so a command is never joined with conversation."""
    if parse(text) is None or not routes_enabled():
        return False
    try:
        return recognised(text, load_catalogue(), agent) is not None
    except (OSError, ValueError):
        return True


def _one_of(fits: list[dict], agent: str) -> dict | None:
    """The one model meant, or None when he must say which. Of one tier's plan and API routes the plan is meant, so a loose
    name never moves him to paid use."""
    open_ = [r for r in fits if r["offered"][agent] == AVAILABLE] or fits
    if len({(family(r), r["tier"]) for r in open_}) != 1:
        return None
    return next((r for r in open_ if r["billing_mode"] == "subscription"), open_[0])


def billing_words(route: dict) -> str:
    return "on your plan, not paid per use" if route["billing_mode"] == "subscription" else "paid per use (API)"


def _list(names: list[str], last: str) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {last} {names[-1]}"


def _offer(catalogue: dict, agent: str, routes: list[dict] | None = None) -> str:
    rows = [r for r in (routes if routes is not None else _choices(catalogue, agent)) if r["offered"][agent] == AVAILABLE]
    parts = []
    for billing in ("subscription", "metered_api"):
        names = list(dict.fromkeys(model_label(r) for r in rows if r["billing_mode"] == billing))
        if names:
            parts.append(f"{_list(names, 'or')} ({'plan' if billing == 'subscription' else 'paid per use'})")
    return "; ".join(parts)


def _said(reply: str, state: str, **more) -> dict:
    return {"reply": reply, "operation": {"type": "model_choice", "state": state, **more}}


def not_done(state: str) -> dict:
    """The answer when a host's write raised. It may have been the second of two writes, so it points at the menu, which shows
    what is stored, and does not claim that nothing changed."""
    why = "it was changed on another device at the same moment" if state == "conflict" else "it could not be saved"
    return _said(f"The model change was not completed: {why}. The ••• menu shows the model in use. You can ask again.", state)


def carry_out(ask: Ask, catalogue: dict, agent: str, *, setting: dict, selection: dict, set_conversation, set_default) -> dict:
    """Do what was asked and say it: {"reply", "operation"}. ``setting`` is the owner's saved choices for this partner,
    ``selection`` this conversation's. ``set_conversation(route_id)`` and ``set_default(route_id)`` are the host's own
    writes, the ones its menu uses; what they raise (a store error, a revision conflict) passes through. Nothing is written
    for a name that is unknown, unclear or not available, and the reply then says that nothing changed."""
    who = PARTNER_WORDS[agent]

    def now(chosen: dict, default_model):
        conv = owner_conversation({"routes": {agent: chosen}}, agent, setting.get("voice"), catalogue, default_model)
        return next_route(catalogue, conversation_role(agent), conv)
    current, default = now(selection, setting.get("model")), now({}, setting.get("model"))
    if ask.name is None:
        return _said(f"Nothing changed. Which model? You can say \"switch to\" and one of these: {_offer(catalogue, agent)}.", "clarify")
    try:
        if ask.name == STANDARD:
            route_id, target = None, default if ask.scope == "conversation" else now({}, None)
        elif ask.name == CURRENT:
            route_id, target = (current or {}).get("route_id"), current
            if current is None:
                raise RouteRefused("route_unknown", "This conversation's model is no longer in the list. Nothing changed.")
        else:
            fits, _ = _matching(catalogue, agent, ask.name)
            if not fits:
                return _said(f"Nothing changed. That model is not offered to {who}. You can choose {_offer(catalogue, agent)}.", "refused")
            target = _one_of(fits, agent)
            if target is None:
                return _said(f"Nothing changed. Which one: {_offer(catalogue, agent, fits)}?", "clarify")
            route_id = target["route_id"]
        check_choice(catalogue, agent, route_id)
    except RouteRefused as exc:
        return _said(exc.message, "refused", code=exc.code)
    name, billing = model_label(target), billing_words(target)
    done = {"route_id": target["route_id"], "billing_mode": target["billing_mode"], "scope": ask.scope}
    lines = []
    if ask.scope in ("conversation", "both"):
        same = chosen_route_id(selection) == route_id          # a repeated request writes nothing and says the same model
        if not same:
            set_conversation(route_id)
        follows = f"follows {who}'s default again: " if route_id is None else "already uses " if same else "now uses "
        lines.append(f"This conversation {follows}{name}, {billing}." + ("" if same else " It applies from your next message."))
    if ask.scope in ("default", "both"):
        if setting.get("model") != route_id:
            set_default(route_id)
        lines.append(f"{name} is {'the standard default again' if route_id is None else 'the default'} for all {who} chats "
                     f"without their own model" + (f", {billing}." if ask.scope == "default" else "."))
        own = route_of(catalogue, chosen_route_id(selection)) if ask.scope == "default" else None
        if own is not None and own["route_id"] != target["route_id"]:
            lines.append(f"This conversation keeps {model_label(own)}, {billing_words(own)}.")
    return _said(" ".join(lines), "verified", **done)
