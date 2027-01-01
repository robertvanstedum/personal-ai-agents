"""The party registry: the ledger's lists come from it, and a new party is one line."""
import pytest

from core.agent_requests import ledger as L
from core.agent_requests import parties as P


def test_ledger_lists_come_from_the_registry():
    assert L.RECIPIENTS == P.names() == ("claude-code", "codex", "grok-build", "grok", "claude-chat")
    assert L.ACTORS == ("mc", "claude-code", "codex", "grok-build", "grok", "claude-chat", "robert")
    assert L.CONNECTED == ("claude-code", "codex", "grok-build")
    assert L.NOT_WAKEABLE == ("grok", "claude-chat")


def test_reach_decides_wakeable():
    assert P.get("codex").wakeable and P.get("claude-code").wakeable and P.get("grok-build").wakeable
    assert P.get("grok-build").can_attend_meetings and not P.get("grok").can_attend_meetings
    assert not P.get("grok").wakeable and not P.get("claude-chat").wakeable
    assert P.get("claude-chat").needs_connected_folder and not P.get("grok").needs_connected_folder
    assert P.get("nobody") is None


def test_senders_only_are_not_parties():
    for name in P.SENDERS_ONLY:
        assert name not in P.names()
        assert name in P.actors()


@pytest.mark.parametrize("bad", [dict(name="Gemini", label="g", reach="plan_app"),
                                 dict(name="two words", label="g", reach="plan_app"),
                                 dict(name="", label="g", reach="plan_app"),
                                 dict(name="gemini", label="Gemini", reach="telepathy")])
def test_a_bad_entry_is_refused_when_written(bad):
    with pytest.raises(ValueError):
        P.Party(**bad)


def test_one_line_adds_a_party(monkeypatch):
    monkeypatch.setattr(P, "PARTIES", P.PARTIES + (P.Party("gemini", "Gemini", "plan_app"),))
    assert "gemini" in P.recipients() and "gemini" in P.not_wakeable() and "gemini" not in P.connected()
    assert P.actors()[-1] == "robert"


def test_refusal_message_names_every_party(tmp_path):
    with pytest.raises(L.Refused) as e:
        L.create_request(str(tmp_path), request_id="r-" + "a" * 24, frm="mc", to="nobody", action="x")
    assert "claude-code, codex, grok-build, grok or claude-chat" in str(e.value)
