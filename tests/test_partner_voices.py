"""The owner's named voice and delivery for MC and CoS (specs/partner-voices-2026-12-30.md): the catalogue, the storage, the
one effective choice. The settings endpoints and what a call is minted with are tested beside each partner's own:
tests/guild/shop_floor/test_mc_model_selector.py, test_mc_voice.py and test_mc_voice_direct.py;
tests/cos/test_cos_plan_routes.py and test_cos_direct_voice.py."""
from __future__ import annotations

import itertools

import pytest

from core.partner_settings import PartnerSettings, VoiceChoiceConflict
from core.realtime_voice import partner_voices as pv
from core.realtime_voice.voice_card import ALLOWED, load_pinned
from domains.cos.direct_voice import CARD_ROOT as COS_CARD
from minimoi_portal.guild_ui.mc_voice_direct import CARD_ROOT as MC_CARD

CARDS = {"mc": MC_CARD, "cos": COS_CARD}
BOTH = pytest.mark.parametrize("partner", ["mc", "cos"])
OWNER = "owner-1"


def chosen(**names):
    return {"voice_names": names, "delivery": None, "voice_revision": 1}


# ── The catalogue ──

@pytest.mark.parametrize("provider", pv.PROVIDERS)
def test_the_catalogue_is_the_allow_list_and_claims_no_presentation_without_a_source(provider):
    rows = pv.catalogue(provider)
    assert {r["id"] for r in rows} == set(ALLOWED[provider])
    for row in rows:
        assert row["presentation"] in ("feminine", "masculine", "neutral") if row["source"] else row["presentation"] == "not recorded"
    assert {p for p, _name in pv.PRESENTATION} <= set(pv.PROVIDERS)
    assert all(name in ALLOWED[p] for p, name in pv.PRESENTATION)


@BOTH
def test_the_repeated_card_voices_are_the_pinned_cards_own(partner):
    assert load_pinned(CARDS[partner])["voices"] == pv.CARD_VOICES[partner]


# ── The deliveries ──

@BOTH
def test_every_delivery_fits_the_card_and_changes_no_language(partner):
    assert len(pv.DELIVERIES) <= 8 and len({d[0] for d in pv.DELIVERIES}) == len(pv.DELIVERIES)
    card = load_pinned(CARDS[partner])
    for key, label, sentence in pv.DELIVERIES:
        text = pv.with_choice(card, {"delivery": key, "voice_revision": 1}, partner)["card"]
        assert text == card["card"] + (f"\n\n{sentence}" if sentence else "")
        assert len(text.encode()) <= 24_000
        if key.startswith("accent-"):
            assert "requested, not guaranteed" in label and "which language stays as set above" in sentence
        assert "always speak" not in sentence.lower()


# ── The storage ──

def test_every_order_of_saves_keeps_the_other_choices(tmp_path):
    def voice(s):
        s.set_voice(OWNER, "xai", s.get(OWNER)["revision"])

    def model(s):
        s.set_model(OWNER, "plan-openai-mid", s.get(OWNER).get("model_revision", 0))

    def name(s):
        s.set_voice_choice(OWNER, s.get(OWNER).get("voice_revision", 0), name=("openai", "sage"))

    def grok_name(s):
        s.set_voice_choice(OWNER, s.get(OWNER).get("voice_revision", 0), name=("xai", "eve"))

    def delivery(s):
        s.set_voice_choice(OWNER, s.get(OWNER).get("voice_revision", 0), delivery="slower")
    for n, order in enumerate(itertools.permutations((voice, model, name, grok_name, delivery))):
        store = PartnerSettings(tmp_path / str(n), "mc")
        for step in order:
            step(store)
        got = store.get(OWNER)
        assert (got["voice"], got["model"], got["voice_names"], got["delivery"]) == \
            ("xai", "plan-openai-mid", {"openai": "sage", "xai": "eve"}, "slower"), [f.__name__ for f in order]
        assert (got["revision"], got["model_revision"], got["voice_revision"]) == (1, 1, 3)


def test_an_old_file_reads_as_before_and_as_the_card_default(tmp_path):
    store = PartnerSettings(tmp_path, "cos")
    old = store.set_voice(OWNER, "xai", 0)
    assert (old["voice"], old["revision"]) == ("xai", 1) and not {"voice_names", "delivery", "voice_revision"} & set(old)
    card = load_pinned(COS_CARD)
    assert pv.with_choice(card, old, "cos") == {**card, "delivery": "card"}
    with pytest.raises(VoiceChoiceConflict) as stale:
        store.set_voice_choice(OWNER, 4, delivery="slower")
    assert stale.value.revision == 0 and store.get(OWNER) == old


@BOTH
def test_the_last_call_is_evidence_apart_from_the_choices(tmp_path, partner):
    store = PartnerSettings(tmp_path, partner)
    assert store.last_call(OWNER) is None and pv.call_line(None) == ""
    store.keep_call(OWNER, provider="xai", requested_model="grok-voice-latest", served_model="unknown", voice="eve", delivery="slower")
    assert "voice_revision" not in store.get(OWNER) and store.get(OWNER)["voice"] is None
    assert pv.call_line(store.last_call(OWNER)) == \
        "Last call: Grok, grok-voice-latest asked for, model served not recorded, voice Eve, delivery Slower · API"


# ── The one effective choice ──

@BOTH
def test_a_name_stays_with_its_provider(partner):
    card = load_pinned(CARDS[partner])
    spoken = pv.with_choice(card, chosen(xai="eve"), partner)
    assert spoken["voices"] == {"openai": card["voices"]["openai"], "xai": "eve"} and card["voices"] == pv.CARD_VOICES[partner]
    crossed = pv.with_choice(card, chosen(openai="eve", xai="sage"), partner)       # each name is the other provider's
    assert crossed["voices"] == card["voices"]


@BOTH
def test_a_withdrawn_name_falls_back_to_the_card_and_the_menu_says_so(partner):
    card = load_pinned(CARDS[partner])
    setting = {**chosen(openai="gone"), "delivery": "gone-too"}
    spoken = pv.with_choice(card, setting, partner)
    assert (spoken["voices"], spoken["card"], spoken["notices"]) == (card["voices"], card["card"], card["notices"])
    view = pv.menu(card, setting, partner, "openai")
    assert "cannot be used any more" in view["note"] and "no longer offered" in view["note"] and view["names"][0]["selected"]


def test_a_card_without_a_voice_is_voiced_by_the_owners_own_choice():
    card = {"card": "Test.", "voices": {"openai": "cedar", "xai": "eve"}, "named": ["openai"], "notices": ["xai voice is unset, using eve"]}
    spoken = pv.with_choice(card, chosen(xai="sal"), "cos")
    assert spoken["named"] == ["openai", "xai"] and spoken["notices"] == [] and spoken["voices"]["xai"] == "sal"
    assert pv.with_choice(card, {}, "cos")["named"] == ["openai"]


@pytest.mark.parametrize("partner,provider,other", [("mc", "openai", "ballad"), ("mc", "xai", "ara"),
                                                    ("cos", "openai", "marin"), ("cos", "xai", "leo")])
def test_the_other_partners_own_voice_is_refused_with_the_reason(partner, provider, other):
    with pytest.raises(pv.VoiceChoiceRefused) as no:
        pv.check_name(partner, provider, other)
    assert no.value.code == "voice_name_reserved" and "own voice" in no.value.message
    row = next(r for r in pv.menu(load_pinned(CARDS[partner]), {}, partner, provider)["names"] if r["id"] == other)
    assert row["available"] is False and "own voice" in row["reason"]
    pv.check_name(partner, provider, None)
