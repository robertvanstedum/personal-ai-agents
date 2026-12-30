"""Counter arithmetic and fixed-source inspection. See specs/partner-effort-replication-p2.md."""
import json
import sys

import pytest

from scripts.partner_learning.effort import review
from scripts.partner_learning.history import digest, encode
from scripts.partner_learning.replica import inspect
from tests.partner_learning.test_tutor import invoke
from scripts.partner_learning import __main__ as app

OK = dict(evaluation_allowed=True, access_current=True)
BASE = dict(OK, environment="production", installation="opaque-site")


def item(day, index, kind="decision"):
    record = dict(BASE, at=f"2026-12-{day}T19:00:00Z", channel="internal", kind=kind,
                  event_sha256=digest(f"{day}-{index}".encode()))
    if kind == "decision":
        record.update(category="operations", complete=True, wrong=False, uncertain=False,
                      unintended_write=False, recovery_seconds=None)
    return record


def packet():
    days = [dict(OK, day=f"2026-12-{day}", decisions_checked=True, internal_checked=True, external_checked=True,
                 events=[item(day, 0), item(day, 1)]) for day in (29, 30)]
    days[0]["events"].append(dict(item(29, 2, "relay"), channel="external"))
    return dict(BASE, days=days, schema="owner-effort/1", timezone="America/Chicago")


def test_count_once_preserve_external_and_missing_days(tmp_path, monkeypatch):
    p = packet()
    p["days"][0]["events"].append(dict(p["days"][0]["events"][-1]))
    tmp_path.chmod(0o700)
    path = tmp_path/"selection.json"
    path.write_bytes(encode(p))
    invoke(tmp_path, monkeypatch, "owner-effort", path)
    out = json.loads(next(tmp_path.glob("owner-effort-*.json")).read_bytes())
    assert out["comparison"] == "lower observed effort"
    assert out["days"][0]["external"] == out["days"][0]["relays"] == 1
    assert out["days"][0]["per_100"] == 50 and out["days"][1]["per_100"] == 0
    assert "opaque-site" not in str(out)


@pytest.mark.parametrize("field,change", [("uat", True), ("off_record", True), ("withdrawn", True),
                                          ("installation", "elsewhere"), ("environment", "staging"),
                                          ("at", "2026-12-29T02:00:00Z"), ("access_current", False),
                                          ("wrong", 0), ("recovery_seconds", -1)])
def test_block_unauthorised_or_invalid_measure(field, change):
    p = packet()
    p["days"][0]["events"][0][field] = change
    with pytest.raises(ValueError):
        review(encode(p))


def test_no_credit_for_partial_or_wrong():
    p = packet()
    last = p["days"][1]
    last["external_checked"] = False
    assert review(encode(p))[0]["days"][1]["per_100"] is None
    last["external_checked"] = True
    last["events"][0]["wrong"] = None
    assert review(encode(p))[0]["comparison"] == "outcome evidence incomplete"
    last["events"][0]["wrong"] = True
    assert review(encode(p))[0]["comparison"] == "review adverse outcome rate"
    last["events"][0]["unintended_write"] = True
    assert review(encode(p))[0]["comparison"] == "investigate unintended write"
    last["events"][0]["category"] = "planning"
    assert review(encode(p))[0]["comparison"] == "different case mix"
    last["events"].clear()
    assert review(encode(p))[0]["comparison"] == "no denominator"


def test_conflicting_duplicate():
    p = packet()
    first = p["days"][0]["events"]
    first.append(dict(first[0], category="planning"))
    with pytest.raises(ValueError):
        review(encode(p))


def test_fixed_inventory_never_transfers_or_prints_owner(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setattr(sys, "argv", ["tool", str(tmp_path), "replica-inventory"])
    app.main()
    data, text = inspect()
    assert data["live_verified"] is False and data["authority"] == "none"
    assert len(data["files"]) == 10 and data["installation_count"] >= 1
    assert all(len(f["sha256"]) == 64 for f in data["files"])
    assert "robert" not in text.lower() and "robert" not in str(data).lower()
    assert next(tmp_path.glob("replica-inventory-*.md")).read_text() == text


def test_boolean_cannot_be_replaced_by_equal_integer():
    p = packet()
    rows = p["days"][0]["events"]
    rows.append(dict(rows[0], wrong=0))
    with pytest.raises(ValueError):
        review(encode(p))


@pytest.mark.parametrize("index", [0, 1])
def test_drift_requires_revisiting_the_file_list(monkeypatch, index):
    from scripts.partner_learning import replica
    monkeypatch.setitem(replica.PINS, list(replica.PINS)[index], "changed")
    with pytest.raises(ValueError, match="pins"):
        inspect()
