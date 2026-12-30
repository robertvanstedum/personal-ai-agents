"""Decision navigation and source boundaries. See specs/partner-decision-memory-p2.md."""
import json
import re

import pytest

from core import occurrences
from core.decision_memory import opening, passages, record_fields
from core.mc_tools.agent_notes_read import occurrence
from core.mc_tools.vault_search import shape, OUTPUT_BYTES
from domains.cos.tool_listener import _occurrence
from tests.occurrences.test_occurrences import row
from tests.partner_work.test_history_boundaries import responses


@pytest.mark.parametrize("reader", ["mc", "cos"])
@pytest.mark.parametrize("source", ["exchange", "note"])
@pytest.mark.parametrize("prefix", ["🌍"*11997, "\x01"*11997, "x"*23997])
def test_jump_uses_visible_record_and_preserves_original(monkeypatch, reader, source, prefix):
    body = "option " + prefix + " correction: deferred until"
    calls = []

    class Record:
        def one(self, actor, number, page=1):
            calls.append((actor, number))
            return dict(row(7, source=source, body=body), body=body)

    def read(at):
        if reader == "mc":
            return occurrence("o-7", start=at + 1)
        result = _occurrence((7, False), at).get_json()
        return result["message"], result["data"]

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    message, facts = read(0)
    assert calls == [(reader, 7)]
    assert "correction:" not in message and "alternatives here" in message
    assert "disposition " + ("start" if reader == "mc" else "offset") in message
    assert not facts["complete_in_reply"] and facts["continuation"]
    assert ("practical test" if reader == "mc" else "priorities") in message
    key, base = ("start", 1) if reader == "mc" else ("offset", 0)
    pos = int(re.search(rf"change {key} (\d+)", message).group(1)) - base
    second, shown = read(pos)
    assert calls == [(reader, 7)] * 2
    assert "correction: deferred until" in second and "Possible wording" not in second
    assert shown["shown_from"] == pos and not shown["complete_in_reply"]


def test_partial_word_and_last_change():
    assert "change start 1" in opening("mc", "correction", 4)[0]
    assert "change here" in opening("mc", "correction", 10)[0]
    assert "change offset 771" in opening("cos", "correction " + "x"*999 + " changed", 100)[0]
    assert not opening("mc", "x"*100000 + " rejected", 12000)
    assert "First 100,000" in opening("mc", "decision " + "x"*100000, 12000)[0]
    assert "Possible wording" in opening("cos", "never rejected", 14)[0]


@pytest.mark.parametrize("status", ["superseded", "approved", "withdrawn", "deliberation", "proposed", "rejected"])
def test_vault_keeps_record_fields_without_claiming_approval(status, monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "production")
    hit = dict(file="a.md", lines=[1, 2], speaker="human", provenance="source", passage="option",
               decision_status=status, decision_authority="record_event", successor_evidence={"text": "OMIT"})
    if status == "superseded":
        hit["decision_gap"] = "successor_evidence_unavailable"
    packet = dict(keyword=[hit], meaning=[], adjacent={})
    data = shape(packet)[1]
    assert len(json.dumps(data, ensure_ascii=False).encode()) <= OUTPUT_BYTES
    assert data["results"][0]["decision_status"] == status
    assert "OMIT" not in str(data)
    for message in responses(packet):
        assert "Decision status describes the record" in message
        assert "Possible wording" not in message and "OMIT" not in message
    assert status in responses(packet)[1]
    if status == "superseded":
        assert data["results"][0]["decision_gap"] in responses(packet)[1]


def test_known_fields_only_and_no_source_text_in_locations():
    assert not record_fields(dict(decision_status="OMIT", decision_authority=[], decision_gap=None))
    hit = dict(cite="OMIT", passage="OMIT rejected because")
    for key in ("private", "off_record", "revoked"):
        assert not passages([dict(hit, **{key: True})])
    assert "OMIT" not in passages([hit])
    assert "disposition #2" in passages([{}, hit])
    assert not passages([dict(hit, passage="x"*12000 + " rejected")])


def test_both_vault_guides_only_use_retained_passages(monkeypatch):
    for k, v in dict(MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                     MINIMOI_MC_TOOLS_ENV="dev", BASE_URL="https://dev.minimoi.ai",
                     MINIMOI_COS_FLOW="1", COS_STORE_ENVIRONMENT="dev").items():
        monkeypatch.setenv(k, v)
    hit = dict(file="a.md", lines=[1, 2], speaker="human", provenance="source", passage="because")
    packet = dict(keyword=[], meaning=[], adjacent=hit)
    assert all("reason #1" in m for m in responses(packet))
    hit["revoked"] = True
    assert all("reason #1" not in m for m in responses(packet))
