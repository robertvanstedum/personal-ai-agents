"""The model menu's rules for both partners, without a host (specs/model-selector-2026-12-30.md, "How it works")."""
import json
from pathlib import Path

import pytest

from core.model_routes import RouteRefused, load_catalogue, role_snapshot_for, route_of, snapshot
from core.model_routes.depth import for_owner_turn
from core.model_routes.last_answer import served_line
from core.model_routes.menu import choose_default, menu_view
from core.model_routes.picker import check_choice, model_options, owner_conversation, with_choice
from core.partner_settings import DefaultModelConflict, PartnerSettings, SettingsConflict

ROOT = Path(__file__).resolve().parents[2]
PRODUCTION = ROOT / "scripts/operations/production_route_catalogue.json"
SOL, GROK, GROK_46 = "plan-openai-mid", "api-xai-strong", "api-xai-mid"
BOTH = pytest.mark.parametrize("agent", ["mc", "cos"])


@pytest.fixture
def cat():
    """The production template with Sol behind the OpenAI voice, as on the hosts."""
    doc = load_catalogue(PRODUCTION)
    doc["voice_routes"] = {a: {"openai": SOL} for a in ("mc", "cos")}
    return doc


def _turn(cat, agent, selection, voice=None, text="Please draft the plan for the board", own=None):
    conv = owner_conversation({"routes": {agent: selection}}, agent, voice, cat, own)
    return for_owner_turn(cat, f"{agent}-conversation", conv, text, attached=False)


def _menu(cat, agent, selection, voice=None, own=None):
    return menu_view(cat, agent, {"voice": voice, "revision": 0, "model": own, "model_revision": 1 if own else 0}, selection.get("last_turn"), selection=selection)


def _selected(view):
    [row] = [o for o in view["model_options"] if o["selected"]]
    return row


def _route(cat, route_id):
    return next(r for r in cat["routes"] if r["route_id"] == route_id)


@BOTH
def test_the_menu_shows_what_the_next_turn_uses_through_a_whole_round(cat, agent):
    selection = {}
    for choice, sent, text in ((None, SOL, "GPT-6 Sol · Plan"), (GROK, GROK, "Grok 4.7 · API"),
                               (GROK_46, GROK_46, "Grok 4.6 · API"), (None, SOL, "GPT-6 Sol · Plan")):
        revision = selection.get("revision", 0)
        selection = with_choice(selection, choice, "now")
        assert selection["revision"] == revision + 1
        assert _turn(cat, agent, selection)["route_id"] == sent
        view = _menu(cat, agent, selection)
        assert view["model"]["text"] == text and _selected(view)["id"] == choice
    assert "route_id" not in selection and "chosen" not in selection


@BOTH
def test_a_voice_change_moves_the_default_but_not_a_chosen_conversation(cat, agent):
    chosen = with_choice({}, GROK_46, "now")
    assert {_turn(cat, agent, chosen, v)["route_id"] for v in (None, "openai", "xai")} == {GROK_46}
    assert _turn(cat, agent, {}, "xai")["route_id"] == GROK
    assert _menu(cat, agent, chosen, "xai")["voice"]["selected"] == "xai"


@BOTH
@pytest.mark.parametrize("marker", [{}, {"chosen": False}, {"chosen": "true"}])
def test_an_unmarked_stored_route_is_ignored(cat, agent, marker):
    legacy = {"route_id": GROK_46, "revision": 4, **marker}
    assert _turn(cat, agent, legacy)["route_id"] == SOL
    assert _selected(_menu(cat, agent, legacy))["id"] is None and _menu(cat, agent, legacy)["model_revision"] == 4
    for route_id in (SOL, GROK):                                     # neither voice is offered: the role's default, not the old id
        _route(cat, route_id)["offered"][agent] = "Off"
    cat["roles"][f"{agent}-conversation"] = {**cat["roles"][f"{agent}-conversation"], "route": "plan-openai-low", "depth_routes": None}
    assert _turn(cat, agent, legacy)["route_id"] == "plan-openai-low"
    assert _menu(cat, agent, legacy)["model"]["route_id"] == "plan-openai-low"


@BOTH
def test_the_list_names_each_model_once_and_leaves_out_what_is_not_a_model_choice(cat, agent):
    _route(cat, "gateway-cos-role")["offered"]["mc"] = "available"
    twin = {**_route(cat, GROK_46), "route_id": "api-xai-mid-again"}
    cat["routes"].append(twin)
    rows = model_options(cat, agent, None, {})
    assert rows[0]["id"] is None and rows[0]["is_default"] and rows[0]["text"] == "Default: GPT-6 Sol · Plan"
    ids = [r["id"] for r in rows[1:]]
    assert not {"api-xai-strong-deep", "api-xai-strong-light", "gateway-cos-role", "api-xai-mid-again"} & set(ids)
    assert {SOL, GROK, GROK_46, "plan-openai-strong"} <= set(ids)
    assert [r["id"] for r in rows[1:] if r["is_default"]] == [SOL]
    assert len({r["text"] for r in rows}) == len(rows)
    kept = model_options(cat, agent, None, with_choice({}, "api-xai-mid-again", "now"))
    assert [r["id"] for r in kept if r["text"] == "Grok 4.6 · API"] == ["api-xai-mid-again"]      # the one in use stays


@BOTH
def test_rows_say_billing_failover_and_why_not_and_never_a_price(cat, agent):
    rows = {r["id"]: r for r in model_options(cat, agent, None, {})}
    assert rows[SOL]["detail"] == "Billing: Plan. If unavailable, falls back to GPT-6 Luna (Plan), then GPT-6.1 Sol (API)."
    assert rows[GROK]["detail"] == ("Billing: API, rate not recorded. If unavailable, falls back to Grok 4.6 (API), "
                                    "then Grok 4.3 (API), then Claude Opus 5.5 (API).")
    opus = rows["plan-anthropic-strong"]
    assert opus["available"] and opus["detail"] == "Billing: Plan. If unavailable, falls back to Claude Opus 5.5 (API)."
    route_of(cat, "plan-anthropic-strong")["offered"][agent] = "No sign-in on this host"
    opus = {r["id"]: r for r in model_options(cat, agent, None, {})}["plan-anthropic-strong"]
    assert not opus["available"] and opus["reason"] in opus["detail"] and opus["reason"]
    assert "$" not in json.dumps(list(rows.values()))


@BOTH
def test_only_a_listed_and_available_model_can_be_chosen(cat, agent):
    check_choice(cat, agent, GROK)
    check_choice(cat, agent, None)
    route_of(cat, "plan-anthropic-strong")["offered"][agent] = "Not proved yet"
    for route_id, code in (("plan-anthropic-strong", "route_unavailable"), ("no-such-route", "route_unknown"),
                           ("Grok 4.7", "route_unknown"), ("api-xai-strong-deep", "route_unknown"),
                           ("api-xai-strong-light", "route_unknown"), ("gateway-cos-role", "route_unknown"),
                           ("api-openai-mid", "route_unknown")):
        with pytest.raises(RouteRefused) as refused:
            check_choice(cat, agent, route_id)
        assert refused.value.code == code, route_id
    cat["roles"][f"{agent}-conversation"]["selectable"] = False
    for route_id in (GROK, None):
        with pytest.raises(RouteRefused) as refused:
            check_choice(cat, agent, route_id)
        assert refused.value.code == "route_not_selectable"
    assert model_options(cat, agent, None, with_choice({}, GROK, "now")) == []


@BOTH
@pytest.mark.parametrize("gone", [False, True])
def test_a_withdrawn_choice_refuses_the_turn_and_the_menu_still_offers_the_default(cat, agent, gone):
    chosen = with_choice({}, GROK_46, "now")
    if gone:
        cat["routes"] = [r for r in cat["routes"] if r["route_id"] != GROK_46]
    else:
        _route(cat, GROK_46)["offered"][agent] = "Key withdrawn"
    with pytest.raises(RouteRefused) as refused:
        _turn(cat, agent, chosen)
    assert "under Model" in refused.value.message and "Nothing was sent" in refused.value.message
    view = _menu(cat, agent, chosen)
    assert _selected(view)["id"] == GROK_46 and not _selected(view)["available"] and view["model_options"][0]["available"]
    check_choice(cat, agent, None)
    assert _turn(cat, agent, with_choice(chosen, None, "now"))["route_id"] == SOL


@BOTH
def test_effort_stays_automatic_on_the_paired_model_only(cat, agent):
    assert _turn(cat, agent, with_choice({}, GROK, "now"), text="Go deep on this")["route_id"] == "api-xai-strong-deep"
    assert _turn(cat, agent, with_choice({}, GROK_46, "now"), text="Go deep on this")["route_id"] == GROK_46


def test_private_and_rooms_never_read_a_choice(cat, tmp_path, monkeypatch):
    from core.model_routes import CATALOGUE_VAR
    conv = {"routes": {"mc": with_choice({}, GROK_46, "now")}}
    path = tmp_path / "routes.json"
    path.write_text(json.dumps(cat))
    monkeypatch.setenv(CATALOGUE_VAR, str(path))
    for role in ("mc-private", "mc-rooms"):
        assert snapshot(cat, role, conv)["route_id"] == GROK == role_snapshot_for("openclaw", role)["route_id"]


def test_the_last_answer_is_the_runtimes_record_not_the_choice(cat):
    turn = {"route_id": SOL, "provider": "openai", "model": "gpt-6-sol", "billing_label": "Plan"}
    assert served_line(cat, {**turn, "served": {"provider": "openai", "model": "gpt-6-astra"}}) == "Last answer: GPT-6 Astra · Plan"
    assert "not recorded" in served_line(cat, {**turn, "served": None})
    selection = {"last_turn": {**turn, "served": {"provider": "openai", "model": "gpt-6-sol"}}}
    assert _menu(cat, "mc", selection)["last_served"] == ""               # a chat that never used the menu stays quiet
    view = _menu(cat, "mc", with_choice(selection, GROK, "now"))
    assert view["model"]["text"] == "Grok 4.7 · API" and view["last_served"] == "Last answer: GPT-6 Sol · Plan"


# ── The owner's default for one partner ──

@BOTH
def test_the_order_is_the_conversations_choice_then_the_owners_default_then_the_voice(cat, agent):
    for voice in (None, "openai", "xai"):
        assert _turn(cat, agent, {}, voice, own=GROK_46)["route_id"] == GROK_46                  # new, or old without a choice
        assert _turn(cat, agent, {"route_id": GROK, "revision": 3}, voice, own=GROK_46)["route_id"] == GROK_46
        assert _turn(cat, agent, with_choice({}, SOL, "now"), voice, own=GROK_46)["route_id"] == SOL
    assert _turn(cat, agent, {}, "xai")["route_id"] == GROK and _turn(cat, agent, {}, own=None)["route_id"] == SOL
    back = with_choice(with_choice({}, SOL, "now"), None, "now")
    assert _turn(cat, agent, back, own=GROK_46)["route_id"] == GROK_46


@BOTH
def test_the_menu_says_what_the_default_is_where_it_comes_from_and_what_it_costs(cat, agent):
    name = {"mc": "MC", "cos": "CoS"}[agent]
    plain = _menu(cat, agent, {})
    assert plain["model_options"][0]["text"] == "Default: GPT-6 Sol · Plan"
    assert plain["partner_default"] == {"id": None, "revision": 0, "in_use": False, "note": "", "partner_label": name,
                                        "standard": "Standard default: GPT-6 Sol · Plan."}
    rows = {r["id"]: r["as_default"] for r in plain["model_options"]}
    assert rows[GROK_46] == f"For all {name} chats without their own model: Grok 4.6, billed per use (API), rate not recorded."
    assert rows[SOL] == f"For all {name} chats without their own model: GPT-6 Sol · Plan."
    view = _menu(cat, agent, {}, own=GROK_46)
    assert view["model_options"][0]["text"] == "Default: Grok 4.6 · API (your default for this partner)"
    assert view["model"]["route_id"] == GROK_46 and _selected(view)["id"] is None
    assert [r["id"] for r in view["model_options"][1:] if r["is_default"]] == [GROK_46]
    assert view["partner_default"]["in_use"] and view["partner_default"]["standard"] == "Standard default: GPT-6 Sol · Plan."
    paid = _menu(cat, agent, {}, "xai", own=SOL)["partner_default"]["standard"]                 # going back can cost too
    assert paid == "Standard default: Grok 4.7, billed per use (API), rate not recorded."
    assert view["voice"]["selected"] == "openai"


@BOTH
@pytest.mark.parametrize("case", ["withdrawn", "gone", "effort", "no_override"])
def test_a_default_that_cannot_be_used_is_ignored_and_the_menu_says_so(cat, agent, case):
    own = "api-xai-strong-deep" if case == "effort" else GROK_46
    if case == "withdrawn":
        _route(cat, own)["offered"][agent] = "Key withdrawn"
    elif case == "gone":
        cat["routes"] = [r for r in cat["routes"] if r["route_id"] != own]
    elif case == "no_override":
        _route(cat, own)["runtime_override"] = False
    assert _turn(cat, agent, {}, own=own)["route_id"] == SOL                                  # unlike a conversation's choice
    view = _menu(cat, agent, {}, own=own)
    assert view["model_options"][0]["text"] == "Default: GPT-6 Sol · Plan" and view["model"]["route_id"] == SOL
    said = view["partner_default"]
    assert said["id"] == own and not said["in_use"] and "The standard default is used." in said["note"]
    assert ("Key withdrawn" in said["note"]) == (case == "withdrawn")


@BOTH
def test_a_fixed_role_has_no_default_of_the_owners(cat, agent):
    cat["roles"][f"{agent}-conversation"]["selectable"] = False
    cat["roles"][f"{agent}-conversation"].pop("depth_routes", None)
    assert _turn(cat, agent, {}, own=GROK_46)["route_id"] == cat["roles"][f"{agent}-conversation"]["route"]
    assert _menu(cat, agent, {}, own=GROK_46)["partner_default"] is None


def test_private_and_rooms_never_read_the_owners_default(cat):
    conv = owner_conversation({}, "mc", None, cat, GROK_46)
    for role in ("mc-private", "mc-rooms"):
        assert snapshot(cat, role, conv)["route_id"] == GROK


@BOTH
def test_voice_and_default_are_kept_apart_in_one_file(cat, agent, tmp_path):
    store = PartnerSettings(tmp_path, agent)
    assert choose_default(store, "o", cat, agent, GROK_46, 0)["model"] == GROK_46               # before any voice
    assert store.get("o")["voice"] is None and store.get("o")["revision"] == 0
    assert store.set_voice("o", "xai", 0)["model"] == GROK_46
    kept = choose_default(store, "o", cat, agent, SOL, 1)
    assert (kept["voice"], kept["revision"], kept["model"], kept["model_revision"]) == ("xai", 1, SOL, 2) and kept == store.get("o")
    with pytest.raises(DefaultModelConflict) as stale:
        choose_default(store, "o", cat, agent, GROK, 1)
    assert stale.value.revision == 2 and not isinstance(stale.value, SettingsConflict)
    with pytest.raises(RouteRefused):
        choose_default(store, "o", cat, agent, "no-such", 2)
    assert store.get("o") == kept
    assert choose_default(store, "o", cat, agent, None, 2)["model"] is None and store.get("o")["voice"] == "xai"
    other = PartnerSettings(tmp_path, "cos" if agent == "mc" else "mc")
    assert "model" not in other.get("o") and "model" not in store.get("someone-else")


def test_a_file_from_before_the_default_reads_as_no_default(tmp_path):
    store = PartnerSettings(tmp_path, "mc")
    path = store._path("o")
    path.parent.mkdir(parents=True)
    path.write_text('{"voice": "xai", "revision": 4, "updated_at": "2026-12-01T00:00:00+00:00"}')
    assert store.get("o") == {"voice": "xai", "revision": 4, "updated_at": "2026-12-01T00:00:00+00:00"}
    assert store.set_model("o", GROK, 0)["revision"] == 4
