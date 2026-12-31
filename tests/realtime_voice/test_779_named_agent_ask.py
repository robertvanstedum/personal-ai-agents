"""Issue 779: a spoken ask, tell or loop-in that names an agent is put to the owner for his yes, never run as a read-only
lookup. The understanding call is made to say "lookup" to everything here, as it did on the call that failed."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guild" / "shop_floor"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cos"))

import test_intent_gateway as gate  # noqa: E402
from core.pending_actions import flow, roots  # noqa: E402
from core.pending_actions.classify import asks_agent, classify  # noqa: E402
from test_direct_contract import HOSTS, driver, host, post, rig  # noqa: E402,F401
from test_intent_gateway import ready  # noqa: E402,F401
from core.pending_actions.store import Store  # noqa: E402


@pytest.fixture(autouse=True)
def kept(tmp_path, monkeypatch):
    """Each host's own store of actions that wait for his yes."""
    for name in ("mc_store", "cos_store"):
        monkeypatch.setattr(roots, name, lambda *a, _s=Store(tmp_path / name, partner=name.split("_")[0]), **k: _s)


def start(r):
    return gate.mc.start(r)["voice_session_id"]


SAID = [  # the three phrasings of the field test, and what waits for his yes
    ("I want you to ask Codex, check voice menu", "Codex", "Check voice menu."),
    ("Loop in Codex on the release plan for Friday", "Codex", "Loop in Codex on the release plan for Friday."),
    ("Lupin Codex on the release plan for Friday", "Codex", "Loop in Codex on the release plan for Friday."),
    ("Tell Claude Code to call Codex about the voice menu", "Claude Code", "Call Codex about the voice menu."),
    ("Okay, could you loop Grok in on the release plan?", "Grok", "Loop in Grok on the release plan."),
    ("Ask MC to tell Codex to check the voice menu", "Codex", "Check the voice menu."),
]
ABOUT = ["What did Codex say?", "Ask MC whether Codex is done", "Ask MC what Codex said about the menu", "I told Codex yesterday that it works",
         "Can you tell me what Codex said?", "Did you ask Codex about the menu?", "Was hat Codex gesagt?", "O que o Codex disse?",
         "Tell Codex's story", "Hast du Codex gefragt?", "The loop in Codex is slow"]
OTHER = ["Frag Codex, ob das Menü geht", "Sag Claude Code, dass der Build fertig ist", "Kannst du bitte Codex fragen, ob das geht?",
         "Hol Codex dazu", "Pergunte ao Codex sobre o plano de sexta", "Diga ao Claude Code para verificar o menu", "Chama o Codex"]


@pytest.mark.parametrize("words, who, text", SAID)
def test_the_words_are_an_ask_with_a_recipient_and_a_text(words, who, text):
    reading = classify(words)
    assert asks_agent(words) and (reading.kind, reading.addressee, reading.text) == ("send", who, text)


@pytest.mark.parametrize("words", ABOUT)
def test_a_question_about_an_agent_is_not_an_ask(words):
    assert not asks_agent(words)


@pytest.mark.parametrize("words, who, text", SAID)
def test_master_craftsman_holds_it_for_a_yes_and_runs_nothing(ready, words, who, text):
    r = ready
    r.cos.intent = lambda body: "lookup"
    sid = start(r)
    got = gate.mc.utter(r, sid, "t1", words).get_json()
    assert got["decision"] == "ask" and got["saved"] is True and "lookup" not in got, got
    assert got["line"].startswith(f"Saved for your approval: to {who}, ") and "confirm_item_id" not in got
    yes = gate.mc.utter(r, sid, "t3", "yes").get_json()
    assert (yes["decision"], yes["action_id"]) == ("confirm", got["action_id"])     # his yes, and only that, lets it go


def test_a_loop_in_with_nothing_to_say_asks_for_the_words(ready):
    ready.cos.intent = lambda body: "lookup"
    got = gate.mc.utter(ready, start(ready), "t1", "Loop in Codex").get_json()
    assert (got["decision"], got["line"]) == ("chat", flow.EMPTY_LINE)


@pytest.mark.parametrize("words", ["Ask MC whether Codex is done", "What did Codex say about the menu?"])
def test_a_question_about_an_agent_is_still_looked_up_at_once(ready, words):
    ready.cos.intent = lambda body: "lookup"
    got = gate.mc.utter(ready, start(ready), "t1", words).get_json()
    assert got["decision"] == "confirm" and got["lookup"] is True, got


@pytest.mark.parametrize("words", OTHER)
def test_german_and_portuguese_are_never_a_lookup_and_he_is_told_nothing_went(ready, words):
    """Only an English command may become an action (issue 776): he hears that, instead of a lookup or silence."""
    ready.cos.intent = lambda body: "lookup"
    got = gate.mc.utter(ready, start(ready), "t1", words).get_json()
    assert got["decision"] == "chat" and got["reason"] == "not_a_command" and "action_id" not in got, got
    assert "say it in English" in got["line"] and got["line"].endswith("Nothing was sent.")


def test_each_host_puts_it_to_him_or_says_plainly_who_sends(host):
    h = host
    got = h.client.post(h.base + f"/session/{h.start()}/utterance", headers=h.headers,
                        json={"conversation_id": h.cid, "owner_item_id": "t1", "text": SAID[1][0]}).get_json()
    assert "lookup" not in got and h.effects() == 0, got
    if h.kind == "CoS":                                      # she has no sender: she says who does, and keeps nothing
        assert (got["decision"], got["line"]) == ("chat", flow.NOT_HERE_LINE)
    elif h.kind == "MC":
        assert got["decision"] == "ask", got
    else:                                                    # a host that keeps no such actions starts none
        assert got["decision"] == "chat" and got["line"].endswith("Nothing was sent.")
