"""Reader, correction and boundary checks for specs/partner-intelligent-partnership-p2.md."""
from unittest.mock import patch
import pytest
from core import occurrences
from core.occurrences import initiative


@pytest.mark.parametrize("question", ["hello", "initiative 0", "initiative 12345", "Initiative 5 and INIT-2026-0007",
                                       "myinitiative 5", "Initiative 55x"])
def test_no_trigger(monkeypatch, question):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("unscoped read"))
    assert not initiative.briefing("mc", question)


def test_no_read_on_prod_off_or_wrong_reader(monkeypatch):
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("unpermitted read"))
    for env, on, actor in [("production", True, "mc"), ("staging", False, "cos"), ("staging", True, "other")]:
        monkeypatch.setenv("MINIMOI_ENV", env)
        monkeypatch.setattr(occurrences, "enabled", lambda: on)
        assert not initiative.briefing(actor, "Initiative 9")


def test_timeout_keeps_turn_usable(monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    with patch.object(occurrences, "enabled", return_value=True), patch.object(occurrences, "record", side_effect=TimeoutError):
        assert not initiative.briefing("mc", "initiative 6")


def test_kept_mc(monkeypatch):
    from minimoi_portal.guild_ui import api
    from types import SimpleNamespace
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setattr(api, "g", SimpleNamespace())
    marks = []
    state = SimpleNamespace(text="ordinary", mark=lambda: marks.append(1))
    with patch.object(initiative, "briefing", return_value="evidence") as read:
        for kept in (None, {"id": "c"}):
            monkeypatch.setattr(api, "_fresh_kept_owner_conversation", lambda *a: kept)
            outside = set()
            result = api._initiative_state(state, {}, "owner", "n", "initiative 2", outside)
            assert bool(outside) == bool(kept)
            if not kept:
                assert result is state
                read.assert_not_called()
            else:
                assert result.text == "ordinary\n\nevidence"
                result.mark()
                assert marks == [1]
                read.assert_called_once_with("mc", "initiative 2")


@pytest.mark.parametrize("words", ["status today", "where does the project stand", "maple orchard",
                                  "What was decided about orchard orchard?", "latest exchange between others"])
def test_no_guess_from_one_word_or_unscoped_question(monkeypatch, words):
    monkeypatch.setenv("MINIMOI_ENV","staging")
    monkeypatch.setattr(occurrences,"enabled",lambda: True)
    class Empty:
        def _run(self, *args):
            pytest.fail("unexpected search")
    monkeypatch.setattr(occurrences,"record",Empty)
    assert not initiative.briefing("mc",words)
