"""Lower models as the fallback (specs/partner-model-switch-and-fallback-2027-01-01.md): the order, the billing rule, the words."""
import json
from pathlib import Path

import pytest

from core.model_routes import load_catalogue, lower_routes, route_of, served_receipt, snapshot, switch_words, switched_route
from core.model_routes.depth import for_owner_turn

TEMPLATE = Path(__file__).resolve().parents[2] / "scripts/operations/production_route_catalogue.json"
BOTH = pytest.mark.parametrize("agent", ["mc", "cos"])


@pytest.fixture
def cat():
    return load_catalogue(TEMPLATE)


def _route(cat, agent, route_id):
    return snapshot(cat, f"{agent}-conversation", {"routes": {agent: {"route_id": route_id}}})


def _order(route, signal="rate_limit"):
    out = []
    while (route := switched_route(route, signal)) is not None:
        out.append(route["route_id"])
        assert len(out) < 9, "the order must end"
    return out


@BOTH
@pytest.mark.parametrize("start, order", [
    ("plan-openai-strong", ["plan-openai-mid", "plan-openai-low", "api-openai-strong"]),
    ("plan-openai-mid", ["plan-openai-low", "api-openai-mid"]),
    ("plan-openai-low", ["api-openai-low"]),
    ("api-xai-strong", ["api-xai-mid", "api-xai-low", "api-anthropic-strong"]),
    ("api-xai-strong-light", ["api-xai-mid", "api-xai-low", "api-anthropic-strong"]),
    ("api-xai-low", ["api-anthropic-low"]),
    ("api-xai-strong-deep", []),
])
def test_a_then_b_then_c_then_the_declared_route(cat, agent, start, order):
    assert _order(_route(cat, agent, start)) == order


@BOTH
def test_the_lower_step_never_changes_the_billing_or_the_provider(cat, agent):
    for route in cat["routes"]:
        for lower in lower_routes(cat, route, agent):
            assert lower["billing_mode"] == route["billing_mode"] and lower["offered"][agent] == "available"
            assert lower["model"].split("-")[:2] == route["model"].split("-")[:2]


@BOTH
def test_a_lower_model_this_host_does_not_offer_is_not_used(cat, agent):
    route_of(cat, "plan-openai-mid")["offered"][agent] = "Withdrawn"
    assert _order(_route(cat, agent, "plan-openai-strong")) == ["plan-openai-low", "api-openai-strong"]


@BOTH
def test_claude_paid_models_have_their_own_order_where_a_host_offers_them(cat, agent):
    for tier in ("strong", "mid", "low"):
        route_of(cat, f"api-anthropic-{tier}")["offered"][agent] = "available"
    assert _order(_route(cat, agent, "api-anthropic-strong")) == ["api-anthropic-mid", "api-anthropic-low"]


def test_an_expired_sign_in_skips_the_models_that_use_the_same_one(cat):
    assert _order(_route(cat, "mc", "plan-openai-strong"), "signin_expired") == ["api-openai-strong"]


def test_the_claude_plans_own_session_is_never_a_target(cat):
    route_of(cat, "plan-anthropic-strong")["offered"]["mc"] = route_of(cat, "plan-anthropic-mid")["offered"]["mc"] = "available"
    assert lower_routes(cat, route_of(cat, "plan-anthropic-strong"), "mc") == []


def test_private_and_rooms_take_the_same_order(cat):
    for role in ("mc-private", "mc-rooms"):
        assert _order(snapshot(cat, role)) == ["api-xai-mid", "api-xai-low", "api-anthropic-strong"]


def test_a_think_hard_turn_still_stops(cat):
    assert switched_route(for_owner_turn(cat, "mc-conversation", {}, "think hard about it"), "rate_limit") is None


def test_the_words_name_both_models_and_the_billing(cat):
    b = switched_route(_route(cat, "mc", "plan-openai-strong"), "rate_limit")
    assert switch_words(b, {"provider": "openai", "model": "gpt-6-sol"}) == (
        "[GPT-6 Astra could not answer (the OpenAI plan hit its rate or usage limit), so this turn ran on GPT-6 Sol, on the "
        "same plan. The next turn tries GPT-6 Astra again.]")
    c = switched_route(b, "rate_limit")
    assert "GPT-6 Astra and GPT-6 Sol could not answer" in switch_words(c, {"provider": "openai", "model": "gpt-6-luna"})
    assert "was not read" in switch_words(c, None) and "ran on" not in switch_words(c, None)
    grok = switched_route(_route(cat, "cos", "api-xai-strong"), "plan_exhausted")
    words = switch_words(grok, {"provider": "minimoi-gateway", "model": "minimoi-xai-mid"})
    assert "ran on Grok 4.6, billed per use" in words and "plan" not in words


def test_moving_from_the_plan_to_paid_is_always_said_with_every_model_that_failed(cat):
    route = _route(cat, "mc", "plan-openai-strong")
    for _ in range(3):
        route = switched_route(route, "rate_limit")
    words = switch_words(route, {"provider": "minimoi-gateway", "model": "minimoi-openai-strong"})
    assert "GPT-6 Astra, GPT-6 Sol and GPT-6 Luna could not answer" in words and "billed per use" in words
    receipt = served_receipt(route, None)
    assert receipt["switched_from"] == "plan-openai-strong" and receipt["billing_label"] == "API"
    assert receipt["passed"] == ["plan-openai-strong", "plan-openai-mid", "plan-openai-low"]
