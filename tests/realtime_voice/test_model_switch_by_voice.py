"""Issue 1076 by voice: "switch to <model>" is recognised without a model call, is never a message to the agent of that name,
waits for his yes, and then runs as his typed turn. Staging, 1 January 2027: the call heard it and the voice answered alone."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/guild/shop_floor"))
sys.path.insert(0, str(ROOT / "tests/cos"))

import test_intent_gateway as gate  # noqa: E402
from core.model_routes import CATALOGUE_VAR  # noqa: E402
from core.realtime_voice.direct_host import is_platform_command  # noqa: E402
from test_intent_gateway import ready  # noqa: E402,F401


@pytest.fixture(autouse=True)
def routes(monkeypatch):
    monkeypatch.setenv(CATALOGUE_VAR, str(ROOT / "scripts/operations/production_route_catalogue.json"))


@pytest.mark.parametrize("words", ["Switch to Grok four point six.", "Switch to GPT six Astra", "Switch to Claude Opus.", "Make it your default"])
def test_it_waits_for_his_yes_and_no_model_hears_it(ready, words):
    def never(body):
        raise AssertionError("the understanding call was asked")
    ready.cos.intent = never
    sid = gate.mc.start(ready)["voice_session_id"]
    got = gate.mc.utter(ready, sid, "t1", words).get_json()
    assert (got["decision"], got["kind"]) == ("ask", "consult") and "line" not in got and ready.turns == []


def test_longer_talk_about_it_is_not_a_request(ready):
    ready.cos.intent = lambda body: "chat"
    sid = gate.mc.start(ready)["voice_session_id"]
    assert gate.mc.utter(ready, sid, "t1", "He told me to switch to Claude Opus and I said maybe").get_json()["decision"] == "chat"


@pytest.mark.parametrize("name", ["mc", "cos"])
def test_both_partners_hear_the_same_words(name):
    from domains.cos.direct_voice import ChiefOfStaff
    from minimoi_portal.guild_ui.mc_voice_direct import _MasterCraftsman
    adapter = {"mc": _MasterCraftsman, "cos": ChiefOfStaff}[name]
    hears = lambda words: is_platform_command(adapter.__new__(adapter), words)     # noqa: E731
    assert hears("Switch to Grok 4.6") and hears("Switch back to your default")
    assert not hears("Make a note that the menu works") and not hears("Yes")


def test_words_around_the_request_wait_for_his_yes_too(ready):
    def never(body):
        raise AssertionError("the understanding call was asked")
    ready.cos.intent = never
    sid = gate.mc.start(ready)["voice_session_id"]
    got = gate.mc.utter(ready, sid, "t1", "Okay, let's switch to Grok 4.6 and try that out.").get_json()
    assert (got["decision"], got["kind"]) == ("ask", "consult") and ready.turns == []
