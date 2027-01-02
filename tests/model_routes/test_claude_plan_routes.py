"""Claude on the owner's plan first, the API only as the fallback, for Master Craftsman (issue 962)."""
import json
from pathlib import Path

import pytest
import yaml

from core.model_routes import load_catalogue, route_of, served_receipt, snapshot, switch_words, switched_route
from core.model_routes.ask import carry_out, recognised

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "scripts/operations/production_route_catalogue.json"
TIERS = ("strong", "mid", "low")


@pytest.fixture
def cat():
    """Production's menu: Claude by API is offered to both partners, and so is his plan."""
    cat = json.loads(json.dumps(load_catalogue(TEMPLATE)))
    for tier in TIERS:
        route_of(cat, f"api-anthropic-{tier}")["offered"] = {"mc": "available", "cos": "available"}
    return cat


def _ask(cat, agent, text):
    wrote = []
    said = carry_out(recognised(text, cat, agent), cat, agent, setting={}, selection={},
                     set_conversation=lambda r: wrote.append(r), set_default=lambda r: wrote.append(r))
    return said["reply"], wrote


@pytest.mark.parametrize("text, tier", [("switch to Opus", "strong"), ("make Claude Opus your default", "strong"),
                                        ("switch to Claude Sonnet 5.5", "mid"), ("switch to Haiku", "low")])
def test_asking_for_claude_chooses_the_plan_by_itself(cat, text, tier):
    reply, wrote = _ask(cat, "mc", text)
    assert wrote == [f"plan-anthropic-{tier}"] and "on your plan, not paid per use" in reply


def test_the_api_is_chosen_only_when_he_says_so(cat):
    reply, wrote = _ask(cat, "mc", "switch to Claude Opus API")
    assert wrote == ["api-anthropic-strong"] and "paid per use (API)" in reply


def test_cos_takes_the_plan_and_keeps_the_api_where_she_is_not_signed_in(cat):
    assert _ask(cat, "cos", "switch to Opus")[1] == ["plan-anthropic-strong"]
    route_of(cat, "plan-anthropic-strong")["offered"]["cos"] = "No sign-in on this host"
    assert _ask(cat, "cos", "switch to Opus")[1] == ["api-anthropic-strong"]


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("signal", ["rate_limit", "plan_exhausted", "signin_expired"])
def test_a_plan_that_cannot_serve_goes_to_the_api_at_the_same_level_and_says_so(cat, tier, signal):
    plan = snapshot(cat, "mc-conversation", {"routes": {"mc": {"route_id": f"plan-anthropic-{tier}"}}})
    api = switched_route(plan, signal)
    assert api["route_id"] == f"api-anthropic-{tier}" and api["tier"] == plan["tier"] and not api["failover"] and not api["lower"]
    served = {"provider": "minimoi-gateway", "model": f"minimoi-anthropic-{tier}"}
    receipt = served_receipt(api, served)
    assert receipt["billing_label"] == "API" and receipt["switched_from"] and receipt["switch_signal"] == signal
    assert "API" in switch_words(api, served)
    assert served_receipt(plan, {"provider": "claude-cli", "model": plan["model"]})["billing_label"] == "Plan"


@pytest.mark.parametrize("tier", TIERS)
def test_the_plan_never_means_an_older_model_than_the_api(tier):
    gateway = yaml.safe_load((ROOT / "services/model_gateway/litellm.prod.yaml").read_text())
    served = next(m["litellm_params"]["model"] for m in gateway["model_list"] if m["model_name"] == f"minimoi-anthropic-{tier}")
    runtime = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())["agents"]["defaults"]
    for path in (None, TEMPLATE):
        ref = f"anthropic/{route_of(load_catalogue(path), f'plan-anthropic-{tier}')['model']}"
        assert ref == served and ref in runtime["modelPolicy"]["allow"] and runtime["models"][ref]["agentRuntime"]["id"] == "claude-cli"
