"""The model menu's rules for both partners, without a host (specs/model-selector-2026-12-30.md, "How it works")."""
import json
from pathlib import Path

import pytest

from core.model_routes import RouteRefused, load_catalogue, role_snapshot_for, snapshot
from core.model_routes.depth import for_owner_turn
from core.model_routes.last_answer import served_line
from core.model_routes.menu import menu_view
from core.model_routes.picker import check_choice, model_options, owner_conversation, with_choice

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


def _turn(cat, agent, selection, voice=None, text="Please draft the plan for the board"):
    conv = owner_conversation({"routes": {agent: selection}}, agent, voice, cat)
    return for_owner_turn(cat, f"{agent}-conversation", conv, text, attached=False)


def _menu(cat, agent, selection, voice=None):
    return menu_view(cat, agent, {"voice": voice, "revision": 0}, selection.get("last_turn"), selection=selection)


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
    assert rows[SOL]["detail"] == "Billing: Plan. If unavailable, falls back to GPT-6.1 Sol (API)."
    assert rows[GROK]["detail"] == "Billing: API, rate not recorded. If unavailable, falls back to Claude Opus 5.5 (API)."
    opus = rows["plan-anthropic-strong"]
    assert not opus["available"] and opus["reason"] in opus["detail"] and opus["reason"]
    assert "$" not in json.dumps(list(rows.values()))


@BOTH
def test_only_a_listed_and_available_model_can_be_chosen(cat, agent):
    check_choice(cat, agent, GROK)
    check_choice(cat, agent, None)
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
