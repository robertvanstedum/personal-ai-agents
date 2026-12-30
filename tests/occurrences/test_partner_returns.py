"""Check page boundaries and follow-up cues on existing occurrence fixtures. See specs/partner-returns-p2.md."""
import pytest

from core import decision_memory
from core.occurrences import reading, told
from tests.occurrences.test_occurrences import NOW, RID, heard, row


def entry(no, kind, age=1):
    return dict(row(no, minutes_ago=age, entry=kind, request=RID), entry=kind, request=RID)


@pytest.mark.parametrize("role", ["mc", "cos"])
def test_result_only_when_shown(role, monkeypatch):
    rows = [entry(1, "result")]
    waiting = dict(rows=rows, total=1, oldest=NOW)
    block, shown = told.compose(role, waiting, heard(0), NOW)
    assert "o-follow:1" in block and shown == [1]
    assert not told._attention(role, rows, [])
    assert not told._attention(role, [dict(rows[0], source="note")], [1])
    assert "requested decision" in told._attention(role, rows + [entry(2, "needs_you")], [1, 2])
    monkeypatch.setattr(told, "MAX_CHARS", len(block)-1)
    trimmed, ids = told.compose(role, waiting, heard(0), NOW)
    assert ids == shown and "o-follow:" not in trimmed


def test_only_later_events_by_real_time_are_candidates():
    rows = [entry(1, "progress"), entry(2, "result", 5), entry(3, "result", 3),
            entry(4, "cancel", 4), entry(5, "needs_you", 3), dict(entry(6, "progress"), happened_at=None)]
    evidence, lines = reading._return_evidence(rows, 0, False)
    assert evidence["later_updates"] == [1]
    assert evidence["references"]["result"] == [2, 3] and evidence["effect"] == "unverified"
    assert "cancellation" in str(lines) and "disagreement" in str(lines)
    assert not reading._return_evidence(rows[1:2] + [dict(rows[2], happened_at=None)], 0, False)[0]["later_updates"]


def test_page_boundary_is_not_evidence_of_result():
    class Record:
        def follow(self, *args):
            return [entry(i, "receipt") for i in range(1, 9)] + [entry(9, "result")]

        def sources(self):
            return {}

    lines, facts = reading.one(Record(), "mc", reading.Follow(1))
    assert facts["return_evidence"]["references"] == {"receipt": list(range(1, 9))}
    assert facts["return_evidence"]["partial_page"]
    assert "receipt o-1, o-2" in str(lines) and "Actual effect unverified" in str(lines)
    assert "only part of the history" in str(lines)
    assert "No result on this page" in str(lines) and "o-9" not in str(lines)
    assert "return_evidence" not in reading.one(type("R", (), {
        "recall": lambda *a: [], "sources": lambda *a: {}})(), "cos", "o-follow:1")[1]


def test_guidance_does_not_turn_an_exception_into_a_rule():
    assert "exception" in str(decision_memory.opening("mc", "correction", 10))
    assert "current observation" in str(decision_memory.opening("cos", "deferred decision", 17))
    assert "current observation" not in str(decision_memory.opening("cos", "decision", 8))


@pytest.mark.parametrize("role", ["cos", "mc"])
def test_buried_decision_cue_preserves_preview_and_exposes_no_hidden_reference(role):
    rows = [entry(1, "result"), entry(999, "needs_you")]
    cue = told._attention(role, rows, [1])
    assert "o-pending" in cue and "999" not in cue
    assert reading.parse("o-find:o-pending") == ("o-pending", False)
    assert reading.parse("o-pending ") is None
