"""Check the shared original reader against the existing fixture and both partner tools.

See specs/partner-intelligent-partnership-p2.md, Checking the evidence during a conversation.
"""
import pytest

from core import occurrences
from core.mc_tools.agent_notes_read import occurrence
from core.occurrences import reading
from domains.cos.tool_listener import _occurrence
from tests.occurrences.test_occurrences import row


@pytest.mark.parametrize("reader", ["mc", "cos"])
@pytest.mark.parametrize("source", ["exchange", "note"])
def test_only_delivered_words_on_each_page(reader, source, monkeypatch):
    # Exercise the real MC and CoS offset conventions on the same authorized record.
    words = ["review the document", "due by", "correction", "deferred", "filed", "owner effort"]
    keys = ["edition", "commitment", "guidance", "alternative", "filing", "effort"]
    prefix = "x" * reading.PAGE_CHARS
    tail = "🌍 " + " / ".join(words)
    body = prefix + tail
    calls = []

    class Record:
        def one(self, actor, number, page=1):
            calls.append((actor, number))
            return dict(row(7, source=source, body=body), body=body)

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)

    def read(at):
        if reader == "mc":
            return occurrence("o-7", start=at + 1)
        answer = _occurrence((7, False), at).get_json()
        return answer["message"], answer["data"]

    first, facts = read(0)
    assert "review_cues" not in facts and "Questions for o-7" not in first
    message, facts = read(len(prefix))
    base = int(reader == "mc")
    assert facts["review_cues"] == {
        "unit": "start" if base else "offset",
        "positions": {k: body.index(w) + base for k, w in zip(keys, words)},
    }
    assert "A location alone is no correction" in message and "No finding or permission" in message
    assert message.count(tail) == 1 and not facts["complete_in_reply"]
    assert calls == [(reader, 7)] * 2


@pytest.mark.parametrize("text", ["", "words", "unfiled", "misfiled", "deferredness", "edition"])
def test_unrelated_or_incomplete_word_has_no_prompt(text):
    assert reading._page_checks("mc", 7, text, 0) == ({}, [])


def test_negation_is_only_a_location_and_repeats_are_bounded():
    hits, lines = reading._page_checks("cos", 7, "never filed SENSITIVE " * 350, 0)
    assert hits["positions"] == {"filing": 6}
    assert len(lines) == 2 and "SENSITIVE" not in str(lines)
    assert "No finding" in lines[0]


def test_missing_original_produces_no_questions():
    class Record:
        def one(self, actor, number, page=1):
            return None

    with pytest.raises(LookupError):
        reading.one(Record(), "mc", 7)


@pytest.mark.parametrize("reader", ["mc", "cos"])
@pytest.mark.parametrize("source,body,shown", [
    ("note", "owner decision", True),
    ("note", "no decision by the owner", True),
    ("note", "owner", False),
    ("note", "homeowner decision", False),
    ("note", "decision", False),
    ("exchange", "owner decision", False),
    ("note", "owner " + "x" * reading.PAGE_CHARS + " decision", False),
], ids=["joint", "negated", "owner-only", "substring", "decision-only", "exchange", "separate-pages"])
def test_decision_note_is_a_question_only(reader, source, body, shown):
    class Record:
        def one(self, actor, number, page=1):
            return dict(row(7, source=source, body=body), body=body)

    lines, facts = reading.one(Record(), reader, 7)
    positions = facts.get("review_cues", {}).get("positions", {})
    assert ("decision_note" in positions) == shown
    if shown:
        assert positions["decision_note"] == body.index("decision") + int(reader == "mc")
        assert "A note alone grants no authority" in str(lines)
        assert "comparable periods" in str(lines)
    assert lines.count(body[:reading.PAGE_CHARS]) == 1
