"""The owner's named voice and delivery for a partner's calls, on top of the reviewed voice card
(specs/partner-voices-2026-12-30.md).

The card (voice_card.py) stays the default and is never changed. ``with_choice`` is the one place where the owner's choice
meets it: everything that needs a voice (the sound asked of the provider, the name the partner says he or she speaks with,
the check that a provider has a voice at all, the menu) reads its result, so they cannot disagree. The same for MC and CoS.

The browser only ever sends ids. The names come from the providers' allow-list, the delivery sentences from ``DELIVERIES``.
"""
from __future__ import annotations

from core.realtime_voice.voice_card import ALLOWED

PROVIDERS = ("openai", "xai")
PROVIDER_WORDS = {"openai": "OpenAI", "xai": "Grok"}
PARTNER_NAMES = {"mc": "Master Craftsman", "cos": "Chief of Staff"}

# Feminine or masculine presentation, only where this repository records it, with where. A name missing here is "not
# recorded": nothing is inferred from the name itself.
_BY_EAR = "judged by the owner's ear, 29 October 2026 (Spec 165 §7)"
_PRACTICE = "given to the men among the practice personas (domains/german/html_server.py)"
_OLDER = "a code comment on the older speech service (domains/german/html_server.py), not on realtime"
PRESENTATION = {
    ("openai", "marin"): ("feminine", _BY_EAR),
    ("openai", "ballad"): ("masculine", _BY_EAR),
    ("openai", "cedar"): ("masculine", _PRACTICE),
    ("openai", "shimmer"): ("feminine", _OLDER),
    ("openai", "echo"): ("masculine", _OLDER),
    ("xai", "ara"): ("feminine", _BY_EAR),
    ("xai", "leo"): ("masculine", _BY_EAR),
    ("xai", "rex"): ("masculine", _PRACTICE),
}

# The voices of the two cards. Each partner runs in a container that holds only its own card and settings, so the other's
# is repeated here; tests/test_partner_voices.py fails when a card changes and this does not.
CARD_VOICES = {"mc": {"openai": "marin", "xai": "leo"}, "cos": {"openai": "ballad", "xai": "ara"}}

# Each id adds one fixed sentence after the card. None may change which language is spoken: the card decides that.
CARD_DELIVERY = "card"
_REQUESTED = " (requested, not guaranteed)"
DELIVERIES = (
    (CARD_DELIVERY, "As the voice card says", ""),
    ("slower", "Slower", "Speak a little more slowly than usual, with short pauses."),
    ("brisk", "Brisker", "Speak a little more briskly than usual, and keep every word clear."),
    ("softer", "Softer", "Speak a little more softly than usual, and keep every word clear."),
    ("plainer", "Plainer", "Keep your tone of voice even and matter-of-fact."),
    ("accent-british", "British accent" + _REQUESTED,
     "When you speak English, use a British accent; when to speak which language stays as set above."),
    ("accent-american", "American accent" + _REQUESTED,
     "When you speak English, use an American accent instead of any English accent named above; when to speak which "
     "language stays as set above."),
    ("accent-austrian-german", "Austrian accent in German" + _REQUESTED,
     "When you speak German, use a natural Austrian accent, never exaggerated; when to speak which language stays as set above."),
)
_SENTENCES = {key: sentence for key, _label, sentence in DELIVERIES}

# Said by the menu where a host's calls do not run through ``with_choice``: the older relayed and managed calls.
NOT_USED = "Calls here use one fixed voice, so these do not change them."
WALK = "MC's calls stay on OpenAI, so these are OpenAI's voices."


class VoiceChoiceRefused(ValueError):
    """A name or delivery the owner cannot choose here; nothing was saved."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def label(name: str) -> str:
    return name[:1].upper() + name[1:]


def catalogue(provider: str) -> list[dict]:
    """Every name on the provider's allow-list: ``{id, label, presentation, source}``. ``presentation`` is feminine,
    masculine, or "not recorded" with no source. That a name is listed does not prove the provider still offers it."""
    out = []
    for name in sorted(ALLOWED[provider]):
        shown, source = PRESENTATION.get((provider, name), ("not recorded", None))
        out.append({"id": name, "label": label(name), "presentation": shown, "source": source})
    return out


def _other(partner: str) -> str:
    return "cos" if partner == "mc" else "mc"


def check_name(partner: str, provider: str, name: str | None) -> None:
    """Refuses (VoiceChoiceRefused) a name that is not this provider's, or that is the other partner's own voice on it. None,
    the card default, is always allowed. Not checked: whether the other partner has chosen the same third voice; his or her
    settings are in another container and cannot be read from here."""
    if provider not in ALLOWED:
        raise VoiceChoiceRefused("voice_name_unknown", "Choose OpenAI or Grok first. Nothing changed.")
    if name is None:
        return
    if name not in ALLOWED[provider]:
        raise VoiceChoiceRefused("voice_name_unknown", f"{PROVIDER_WORDS[provider]} has no voice with that name here. Nothing changed.")
    if CARD_VOICES[_other(partner)][provider] == name:
        raise VoiceChoiceRefused("voice_name_reserved", f"{label(name)} is {PARTNER_NAMES[_other(partner)]}'s own voice on "
                                 f"{PROVIDER_WORDS[provider]}. The two keep different voices. Nothing changed.")


def check_delivery(delivery: str | None) -> None:
    if delivery is not None and delivery not in _SENTENCES:
        raise VoiceChoiceRefused("delivery_unknown", "That delivery is not on the list. Nothing changed.")


def name_for(setting: dict | None, partner: str, provider: str, default: str | None) -> tuple[str | None, bool, str]:
    """(the voice a call on ``provider`` uses, whether the owner chose it, a note for the menu). A saved name that can no
    longer be used is ignored, not refused, so a withdrawn name never stops a call; the note says so. Only the name saved for
    this provider is read."""
    saved = ((setting or {}).get("voice_names") or {}).get(provider)
    if saved is None or saved == default:
        return default, False, ""
    try:
        check_name(partner, provider, saved)
    except VoiceChoiceRefused:
        return default, False, "Your chosen voice cannot be used any more. The card default is used."
    return saved, True, ""


def delivery_for(setting: dict | None) -> tuple[str, str, str]:
    """(the delivery's id, its sentence, a note for the menu); an id no longer listed reads as the card's own delivery."""
    saved = (setting or {}).get("delivery")
    if saved is None:
        return CARD_DELIVERY, "", ""
    if saved not in _SENTENCES:
        return CARD_DELIVERY, "", "Your chosen delivery is no longer offered. The card's is used."
    return saved, _SENTENCES[saved], ""


def with_choice(card: dict, setting: dict | None, partner: str) -> dict:
    """The card as a call uses it: the owner's names in ``voices`` (and in ``named``, since a chosen name is a named one), the
    delivery's sentence after the card's text, and ``delivery``, its id. The card given is not touched. With no choice every
    field but ``delivery`` is the card's own."""
    voices, named, notices = dict(card["voices"]), list(card.get("named") or ()), list(card.get("notices") or ())
    for provider in PROVIDERS:
        name, chosen, _note = name_for(setting, partner, provider, voices.get(provider))
        if chosen:
            voices[provider] = name
            named = [*named, *([] if provider in named else [provider])]
            notices = [n for n in notices if not n.startswith(f"{provider} ")]      # "voice is unset" is no longer true
    delivery, sentence, _note = delivery_for(setting)
    return {**card, "card": card["card"] + (f"\n\n{sentence}" if sentence else ""), "voices": voices, "named": named,
            "notices": notices, "delivery": delivery}


def menu(card: dict, setting: dict | None, partner: str, provider: str, calls: str = "") -> dict:
    """The menu's two rows for the provider shown. ``calls``: this host's own words where its calls do not follow the choice
    shown (NOT_USED, WALK). Every name of the provider is listed; one that cannot be chosen says why."""
    default = card["voices"].get(provider) if provider in (card.get("named") or ()) else None
    name, chosen, note = name_for(setting, partner, provider, default)
    rows = [{"id": None, "text": f"Card default: {label(default) if default else 'not set'}", "available": True, "reason": None,
             "selected": not chosen, "detail": ""}]
    for item in catalogue(provider):
        if item["id"] == default:
            continue
        reserved = CARD_VOICES[_other(partner)][provider] == item["id"]
        known = item["presentation"] != "not recorded"
        rows.append({"id": item["id"], "text": f"{item['label']} · {item['presentation']}" if known else item["label"],
                     "available": not reserved, "selected": chosen and item["id"] == name,
                     "reason": f"{PARTNER_NAMES[_other(partner)]}'s own voice" if reserved else None,
                     "detail": "" if known else "Male or female is not recorded for this voice."})
    elsewhere = next(p for p in PROVIDERS if p != provider)
    kept, kept_chosen, _note = name_for(setting, partner, elsewhere, card["voices"].get(elsewhere))
    other = f"Each provider has its own voices. {PROVIDER_WORDS[elsewhere]} keeps {label(kept)}." if kept_chosen else ""
    delivery, _sentence, delivery_note = delivery_for(setting)
    return {"provider": provider, "revision": int((setting or {}).get("voice_revision") or 0), "names": rows,
            "deliveries": [{"id": None if key == CARD_DELIVERY else key, "text": text, "selected": key == delivery}
                           for key, text, _s in DELIVERIES],
            "note": " ".join(filter(None, (note, delivery_note, other, calls)))}


def call_line(record: dict | None) -> str:
    """The menu's line on the last call started, from what the server asked for and what the provider named. Speech is always
    billed per use, whatever plan the chat's model is on. "" when no call is recorded."""
    if not isinstance(record, dict) or record.get("provider") not in PROVIDER_WORDS:
        return ""
    served = record.get("served_model")
    model = served if served and served != "unknown" else f"{record.get('requested_model') or 'model not recorded'} asked for, model served not recorded"
    delivery = record.get("delivery")
    how = f", delivery {next((text.removesuffix(_REQUESTED) for key, text, _s in DELIVERIES if key == delivery), delivery)}" \
        if delivery and delivery != CARD_DELIVERY else ""
    return f"Last call: {PROVIDER_WORDS[record['provider']]}, {model}, voice {label(str(record.get('voice') or 'not recorded'))}{how} · API"
