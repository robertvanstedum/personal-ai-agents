"""#776: only a confident English command becomes a note, a send, or an approval.

The 4 Dec phantoms stay conversation. An English note is asked, in the existing
waiting-action flow, and nothing is saved until a later yes. A lookup, a read-back
and a summary are not gated. Yes and no have to be English. Master Craftsman and
Chief of Staff share the direct host, so both are in the host matrix.
"""
import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guild" / "shop_floor"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cos"))

from core.realtime_voice.command_gate import (  # noqa: E402
    HEARD_AS_CONVERSATION, blocks, refusal_line, score_from_logprobs,
)
import core.realtime_voice.direct_host as core  # noqa: E402
from test_direct_contract import host, rig  # noqa: E402,F401

PHANTOM_NOTE = "Hey MiniMoi, make a note that Mr. Singh agreed to the new terms."
PHANTOM_GERMAN = (
    "The Clan der Children of the Ilmarinen wird in der Saga als eine der "
    "mächtigsten und am längsten bestehenden Clans der Elven erwähnt."
)
NOTE = {
    "test adapter": "save a note: the kiln is hot",
    "MC": "make a note that the kiln is hot",
    "CoS": "save a note that the kiln is hot",
}


def utter(h, sid, item, text, confidence=None):
    body = {"conversation_id": h.cid, "owner_item_id": item, "text": text}
    if confidence is not None:
        body["confidence"] = confidence
    return h.client.post(h.base + f"/session/{sid}/utterance", headers=h.headers, json=body)


def test_english_is_the_command_or_the_function_words_and_a_low_score_blocks():
    assert blocks(PHANTOM_NOTE, 0) is True
    assert blocks(PHANTOM_NOTE, 0.79) is True
    assert blocks(NOTE["MC"], 0.8) is False
    assert blocks(PHANTOM_GERMAN, 0.99) is True
    assert blocks("What did Codex say?") is False
    assert blocks(NOTE["MC"]) is False
    # Command words before any letter rule. A name or a café does not make the line another language.
    assert blocks("Tell Codex to check the Müller account") is False
    assert blocks("Remind me about the café meeting") is False
    assert blocks("Check the voice menu") is False
    assert blocks("Check voice menu on Dev") is False
    assert blocks("Close item 12.") is False
    # The 4 Dec garble is not an English command. A missing score does not admit it.
    assert blocks("Check hois maine") is True
    assert blocks("Pergunte ao Codex sobre o plano de sexta") is True
    assert blocks("Eu quero falar com o Codex sobre o plano") is True
    assert blocks("I am going to die laughing") is False
    assert blocks("Ja, passt so", 0.99) is True
    # "me", "as" and "will" are ordinary Portuguese and German, and "am" plus "in" is not English.
    assert blocks("Me avisa quando terminar") is True
    assert blocks("Coloca as notas no quadro") is True
    assert blocks("Ich will das auf die Liste setzen") is True
    assert blocks("Am Montag in der Früh") is True
    assert blocks("Ja, mach das") is True
    assert blocks("sim, pode") is True
    # An English command that is blocked is said back. Another language stays ordinary conversation.
    assert refusal_line(PHANTOM_NOTE) == HEARD_AS_CONVERSATION
    assert refusal_line("Mach mir einen Merkzettel für die Pinnwand, dass wir Ton brauchen.") is None
    assert refusal_line("Ja, mach das") is None


def test_a_score_is_the_mean_token_probability_and_absent_logprobs_are_not_a_score():
    assert score_from_logprobs(None) is None
    assert score_from_logprobs([]) is None
    assert score_from_logprobs([{"token": "a"}]) is None
    assert score_from_logprobs([{"logprob": True}]) is None
    assert score_from_logprobs([{"logprob": 0}]) == 1.0
    got = score_from_logprobs([{"logprob": -0.693147}, {"logprob": -0.693147}])
    assert got == pytest.approx(math.exp(-0.693147), abs=1e-6)
    assert 0 <= got <= 1


def test_the_4_dec_phantoms_make_no_note_and_an_english_note_only_waits(host, monkeypatch):
    h = host
    sid = h.start()
    # The live call heard these as a note. The grammar does not, because of the
    # "Hey MiniMoi" prefix and the German wording, so the test hears them that way.
    real = core.fast_label

    def heard_as_note(adapter, grammar, text, waiting):
        if text in (PHANTOM_NOTE, "Mach mir einen Merkzettel für die Pinnwand, dass wir Ton brauchen."):
            return "note"
        return real(adapter, grammar, text, waiting)

    monkeypatch.setattr(core, "fast_label", heard_as_note)
    singh = utter(h, sid, "t1", PHANTOM_NOTE, 0).get_json()
    assert singh["decision"] == "chat" and singh["reason"] == "not_a_command", singh
    assert singh["line"] == HEARD_AS_CONVERSATION and "action_id" not in singh
    german = utter(h, sid, "t2", PHANTOM_GERMAN, 0.99).get_json()
    assert german["decision"] == "chat" and "action_id" not in german, german
    quiet = utter(h, sid, "t3", "Mach mir einen Merkzettel für die Pinnwand, dass wir Ton brauchen.").get_json()
    assert quiet["decision"] == "chat" and "line" not in quiet and "action_id" not in quiet, quiet
    ask = utter(h, sid, "t5", NOTE[h.kind]).get_json()
    assert ask["decision"] == "ask" and "read_back" not in ask, ask
    low = utter(h, sid, "t7", NOTE[h.kind], 0.79).get_json()
    assert low["decision"] == "chat" and low["reason"] == "not_a_command", low
    assert low["line"] == HEARD_AS_CONVERSATION and "action_id" not in low
    assert h.effects() == 0


def test_a_german_yes_does_not_confirm_and_an_english_yes_does(host):
    h = host
    sid = h.start()
    ask = utter(h, sid, "t1", NOTE[h.kind], 0.8).get_json()
    assert ask["decision"] == "ask", ask
    h.client.post(h.base + f"/session/{sid}/utterance/{ask['action_id']}/asked", headers=h.headers,
                  json={"after_item": "t1"})
    held = utter(h, sid, "t3", "ja, mach das", 0.99).get_json()
    assert held["decision"] == "chat" and held["reason"] == "not_a_command" and "action_id" not in held, held
    assert "line" not in held and h.effects() == 0
    yes = utter(h, sid, "t5", "yes", 0.8).get_json()
    assert yes["decision"] == "confirm" and yes["action_id"] == ask["action_id"], yes


def test_a_gated_decision_logs_the_score_and_not_the_words(host, caplog):
    import logging
    caplog.set_level(logging.INFO)
    h = host
    sid = h.start()
    utter(h, sid, "t1", NOTE[h.kind], 0.8)
    utter(h, sid, "t3", PHANTOM_NOTE, 0)
    lines = [r.getMessage() for r in caplog.records if "direct voice decision:" in r.getMessage()]
    assert any("score=0.80" in line for line in lines), lines
    assert any("score=0.00" in line for line in lines), lines
    assert NOTE[h.kind] not in "\n".join(lines) and "Singh" not in "\n".join(lines)


def test_an_empty_note_asks_what_to_say_and_saves_nothing(host):
    h = host
    sid = h.start()
    heard = utter(h, sid, "t1", "Yeah, make a note").get_json()
    assert heard["decision"] == "chat" and heard["reason"] == "empty_note", heard
    assert heard["line"] == "What should the note say? Nothing was saved."
    assert "action_id" not in heard and h.effects() == 0
    kept = utter(h, sid, "t3", NOTE[h.kind]).get_json()
    assert kept["decision"] == "ask" and "action_id" in kept, kept


def test_a_saved_note_is_spoken_with_its_words_and_a_stall_is_not():
    from core.realtime_voice.direct_host import _saved_line
    saved = _saved_line({"kind": "note", "text": "Make a note to check voice on dev"},
                        {"ok": True, "outcome": "done", "saved": True, "spoken": "It's still running."})
    assert saved["saved_words"] == "check voice on dev"
    assert saved["spoken"] == "Saved: check voice on dev."
    stall = _saved_line({"kind": "note", "text": "Yeah, make a note to check voice on dev"},
                        {"ok": True, "outcome": "done", "spoken": "It's still running."})
    assert stall["outcome"] == "pending" and stall["spoken"] == ""
    send = _saved_line({"kind": "consult", "text": "Tell Claude Code to check the voice"},
                       {"ok": True, "outcome": "done", "spoken": "It's still running."})
    assert send["spoken"] == "It's still running." and send["outcome"] == "done"


def test_a_score_that_is_not_a_probability_is_refused(host):
    h = host
    sid = h.start()
    for confidence in (True, "high", 1.5, -0.01):
        got = utter(h, sid, "t1", NOTE[h.kind], confidence)
        assert got.status_code == 422, (confidence, got.status_code, got.get_json())
    assert h.effects() == 0
