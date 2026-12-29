"""Chief of Staff reaches builders only through Master Craftsman (the owner's decision). The refusal stands; these tests hold the
words she is given, which were inexact on 28 December (issue 1032), and when they apply."""
import pytest

from domains.cos import mc_send


@pytest.mark.parametrize("text", [
    "Yes we need a full discussion.  MC - can you ask claude code to review this as well.",
    "Ask Codex what it thinks.", "Please tell Grok about this.", "Have Claude review it.",
    "Send this to Claude Code for a review.", "Can you pass the brief to Grok?"])
def test_a_request_for_a_builder_is_recognised(text):
    assert mc_send._BUILDER_ASKED.search(mc_send._masked(text))


@pytest.mark.parametrize("text", [
    "What do you think of the brief?", "Send this to MC.", "Codex said the build passed.",
    "Claude Code reviewed it yesterday.", "Send me the summary."])
def test_other_messages_are_not(text):
    assert not mc_send._BUILDER_ASKED.search(mc_send._masked(text))


def test_the_words_say_the_route_plainly_and_offer_it():
    words = mc_send.BUILDERS_THROUGH_MC
    assert "reached through Master Craftsman" in words and "offer to ask Master Craftsman" in words
    assert "Ask MC to ask Claude Code: " in words and "Ask MC to ask Codex: " in words
    assert "Ask MC to ask Grok" not in words          # that relay names Claude Code and Codex only; Grok is asked in MC's chat
    assert "A bare yes does not choose a recipient" in words


def test_the_route_she_names_is_one_the_relay_accepts():
    for agent in ("Claude Code", "Codex"):
        assert mc_send.parse(f"Ask MC to ask {agent}: what is new?") is not None
