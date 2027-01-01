"""Check the handoff/host boundary for both partner tools. See specs/partner-handoff-recall-p2.md."""
from datetime import datetime, timezone
import json

import pytest

from core.jobs import health
from core.occurrences import reading
from core.partner_work import delivery
from tests.occurrences.test_occurrences import row

NOW = datetime(2026, 12, 31, 22, tzinfo=timezone.utc)
NEW, OLD = "a1" * 20, "b2" * 20
QUESTION = f"Staging portal and CoS scheduler deployed {NEW}"


@pytest.fixture
def host(tmp_path, monkeypatch):
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setenv("MINIMOI_ROLE", "standby")
    path = tmp_path / "staging-delivery.json"
    monkeypatch.setattr(delivery, "_FILE", path)
    def write(**updates):
        doc = dict(format=health.DELIVERY_FORMAT, recorded_at="2026-12-31T21:00:00Z", status="deployed",
                   release="candidate", commit=NEW, by="builder", branches=["topic"], confirmed=True,
                   containers=[dict(name="minimoi-portal", promoted=True, commit=NEW),
                               dict(name="minimoi-cos-scheduler", promoted=False, commit=OLD)])
        path.write_text(json.dumps(dict(doc, **updates)))
    write()
    return write


@pytest.mark.parametrize("role", ["mc", "cos"])
def test_one_service_is_not_both(host, role):
    class Record:
        def one(self, *args, **kwargs):
            return dict(row(9, source="handoff", body=QUESTION), body=QUESTION)
    lines, _ = reading.one(Record(), role, 9, now=NOW)
    assert any("minimoi-portal:" in l and "exact revision match" in l for l in lines)
    assert any("minimoi-cos-scheduler:" in l and "outside this change" in l for l in lines)
    assert "Historical image evidence only" in str(lines)
    assert OLD[:9] not in str(lines)


def test_rollback_names_observed_revision_and_withdrawn_target_separately(host):
    host(status="rolled_back", containers=[dict(name="minimoi-portal", promoted=True, commit=OLD)])
    lines = delivery.delivery_check("cos", QUESTION, NOW)
    assert f"rollback of {NEW[:9]}" in lines[0]
    assert OLD[:9] in lines[1] and "rollback recorded" in lines[1]
    assert "revision unknown" in lines[2] and "exact revision match" not in str(lines)


@pytest.mark.parametrize("words,expected", [(NEW[:9], "prefix only"), (OLD, "different revision"),
                                             (NEW + " or " + OLD, "no single revision"), ("", "no single revision")])
def test_no_inference_from_ambiguous_or_different_code(host, words, expected):
    assert expected in str(delivery.delivery_check("mc", "staging portal " + words, NOW))


def test_unknown_stays_unknown(host):
    for updates, expected in [({"confirmed":False}, "no delivery conclusion"),
                              ({"recorded_at":"2027-01-01T00:00:00Z"}, "unavailable"),
                              ({"containers":[]}, "revision unknown"), ({"commit":"invalid"}, "unavailable")]:
        host(**updates)
        assert expected in str(delivery.delivery_check("mc", QUESTION, NOW))
    delivery._FILE.unlink()
    assert "unavailable" in str(delivery.delivery_check("mc", QUESTION, NOW))


def test_no_host_read_on_ordinary_text_or_outside_scope(host, monkeypatch):
    monkeypatch.setattr(health, "read_delivery", lambda _: pytest.fail("unexpected read"))
    for role, text in [("guest", QUESTION), ("mc", "production portal"), ("cos", "staging the design")]:
        assert not delivery.delivery_check(role, text, NOW)
    monkeypatch.setenv("MINIMOI_ENV", "production")
    assert not delivery.delivery_check("mc", QUESTION, NOW)


def test_old_or_mixed_environment_report_cannot_establish_effect(host):
    old = delivery.delivery_check("mc", QUESTION, NOW, claim_at=NOW)
    assert "predates" in str(old) and "exact revision match" not in str(old)
    mixed = delivery.delivery_check("cos", QUESTION + " in production too", NOW)
    assert "no single revision" in str(mixed)


def test_broken_file_cannot_break_the_owner_turn(host, monkeypatch):
    def broken(_):
        raise RecursionError
    monkeypatch.setattr(health, "read_delivery", broken)
    assert "unavailable" in str(delivery.delivery_check("cos", QUESTION, NOW))
