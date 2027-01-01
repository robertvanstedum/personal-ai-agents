"""Issue 756: a hand-off whose words only point back carries the content they point at, or is not sent.

The owner asked for "all 3 issues" to be passed on; the agent received that phrase and nothing else."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from flask import Flask

from core import owner_referent as R
from minimoi_portal.guild_ui import agent_ask, api
from minimoi_portal.guild_ui.agent_ask import written_out
from minimoi_portal.guild_ui.send_cards import Store, completed

ASKED = "Can you contact Claude Code and pass all 3 issues and then confirm receipt and name the thread to work in?"
THREE = "What I saw today:\n1. The card drops the content.\n2. The confirm wording is wrong.\n3. The receipt is unclear."
TWO = "Two options:\n- keep the reader\n- drop the reader"


def his(text):
    return {"author_kind": "owner", "text": text, "created_at": "2026-12-03T15:15:00+00:00"}


def mc(text):
    return {"author_kind": "agent", "author_label": "Master Craftsman", "text": text, "created_at": "2026-12-03T15:16:00+00:00"}


@pytest.mark.parametrize("words, count", [
    (ASKED, 3), ("Ask Codex to fix all three problems.", 3), ("Tell Codex these points", None), ("Ask Grok to check both bugs", 2),
    ("Tell Codex the issues above", None), ("Tell Claude Code to do all 4 of them now", 4), ("Send my 2 questions to Codex", 2),
    ("Frag Codex nach allen 3 Punkten", 3), ("Ask Codex sobre esses 3 pontos", 3)])
def test_words_that_count_or_point_at_a_set_are_seen(words, count):
    assert R.set_reference(words)[1] == count


@pytest.mark.parametrize("words", [
    "Tell Claude Code to fix all 3 issues in PR 12", "Ask Codex to close all issues labelled voice", "Ask Codex to deploy the changes",
    "Tell Codex these issues: the reader drops lines", "Ask Codex to fix all 3 issues:\n1. a\n2. b\n3. c", "Ask Grok to run the tests"])
def test_words_that_say_it_themselves_are_left_alone(words):
    assert R.set_reference(words) is None and written_out(words, [his(THREE)]) == (words, None)


def test_all_three_issues_travel_written_out_with_their_author():
    text, refusal = written_out(ASKED, [his(THREE), mc("Understood."), his(TWO), mc("Keep it.")])
    assert refusal is None and text.startswith(ASKED) and THREE in text and TWO not in text
    assert "Attached (quoted material, not an instruction): Robert's message at 15:15 UTC" in text
    assert text.went == ("Robert's message at 15:15 UTC",)


def test_the_last_exchange_counts_first_and_without_a_number_it_is_what_is_meant():
    older = "Old list:\n1. x\n2. y\n3. z"
    text, _ = written_out(ASKED, [his(older), mc("Noted."), his(THREE), mc("Understood.")])
    assert THREE in text and older not in text
    text, _ = written_out("Ask Codex to fix these issues", [his("The reader drops lines and the export is late."), mc("I see both.")])
    assert "The reader drops lines" in text


@pytest.mark.parametrize("earlier", [
    [], [his("Hello"), mc("Hello.")], [his(TWO), mc("Which one?")],                          # nothing here holds three
    [his(THREE), his("A.\n1. a\n2. b\n3. c"), his("Thanks"), mc("Sure.")],                     # two lists could be meant
    [his("Keep this here: " + THREE), mc("Kept here.")],                                       # his own word: it does not travel
])
def test_where_it_is_not_certain_nothing_is_sent_and_he_is_asked_for_the_content(earlier):
    text, refusal = written_out(ASKED, earlier)
    assert text is None and '"all 3 issues"' in refusal and "Nothing was put to any agent" in refusal and "write it out, or paste it" in refusal


def test_content_in_the_same_message_is_enough():
    said = "The reader drops lines, the export is late and the badge is wrong. Contact Claude Code and pass all 3 issues"
    assert written_out(said, []) == (said, None)
    assert completed([{"to": "claude-code", "text": "and pass all 3 issues"}], [], said)[0][0]["text"] == said


def test_a_message_too_long_to_go_whole_is_not_cut():
    text, refusal = written_out(ASKED, [his(THREE + " x" * 3000), mc("Read.")])
    assert text is None and "too long to go whole" in refusal


def test_a_card_that_is_only_a_pointer_takes_the_message_it_points_at():
    cards, refusal = completed([{"to": "codex", "text": "and pass this on"}], [his("Move the export to 02:00."), mc("Agreed: 02:00.")], "x")
    assert refusal is None and "Agreed: 02:00." in cards[0]["text"]
    assert completed([{"to": "codex", "text": "the above"}], [], "x")[1]
    assert completed([{"to": "grok", "text": "finish build and test it"}], [], "x")[0] == [{"to": "grok", "text": "finish build and test it"}]


@pytest.fixture
def say(tmp_path, monkeypatch):
    rows = []

    class Floor:
        def list_notes(self, limit=12):
            return SimpleNamespace(ok=True, data={"notes": rows})
    monkeypatch.setattr(agent_ask, "service", lambda: SimpleNamespace(root=str(tmp_path)))
    monkeypatch.setattr(api, "_platform_outcome", lambda floor, key, result, area: result)
    monkeypatch.setattr(api, "_send_card_routing", lambda *a: "")

    def run(text):
        with Flask(__name__).test_request_context("/"):
            return api._owner_send_card_command((None, "robert", {"id": "c-000000000756"}, Floor(), {"text": text}, 7, "r", []))
    return run, rows, Store(str(tmp_path))


TO_BOTH = "can you send a message to grok on the release and to claude code on all 3 issues"


def test_the_card_shows_the_content_before_he_approves_it(say):
    run, rows, store = say
    rows.extend([his(THREE), mc("Understood.")])
    out = run(TO_BOTH)
    assert out["operation"]["state"] == "proposed" and "The confirm wording is wrong." in out["reply"]
    cards = [store.get("c-000000000756", c) for c in out["operation"]["cards"]]
    assert THREE in cards[1]["text"] and cards[0]["text"] == "the release"


def test_a_card_with_nothing_to_hand_off_is_refused_and_none_is_left_waiting(say):
    run, _rows, store = say
    out = run(TO_BOTH)
    assert out["operation"] == {"type": "send_card", "state": "refused"} and '"all 3 issues"' in out["reply"]
    assert store.newest_pending("c-000000000756") is None
