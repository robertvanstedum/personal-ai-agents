"""Check chronology, admission and scope with mechanical inputs. See specs/partner-decision-trace-p2.md."""
import json

import pytest

from scripts.partner_learning.trace import compare
from tests.partner_learning.test_offline import event
from tests.partner_learning.test_tutor import invoke

EARLY = "2026-12-29T23:00:00Z"
LATE = "2026-12-30T01:00:00Z"


def entry(key, **changes):
    values = dict(stage="alternative", available_at=EARLY, decision_id="d", value="private-words")
    return event(key, **dict(values, **changes))


def test_trace_in_private_directory(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    path = tmp_path / "input.json"
    path.write_text(json.dumps([entry("a"), entry("b", claim="later", stage="delivery", scope="delivery",
                                                 available_at=LATE)]))
    invoke(tmp_path, monkeypatch, "decision-trace", "MC", "d", EARLY, LATE, path)
    report = next(tmp_path.glob("trace-*.md")).read_text()
    data = json.loads(next(tmp_path.glob("trace-*.json")).read_bytes())
    assert "private-words" not in report and "| Delivery | unknown | 1 direct |" in report
    assert "| Outcome | unknown | unknown |" in report and data["authority"] == "none"
    assert "b" not in data["at_decision"]["records"]
    assert data["at_review"]["records"]["b"]["revision"] == "1"


def test_admission_and_arrival():
    rows = [entry("one", visible_to=["MC", "CoS"], available_at={"MC": EARLY, "CoS": LATE}),
            entry("x", evaluation_allowed=False, value="secret"), entry("y", material="tutor", value="secret"),
            entry("z", available_at="2027-01-01T01:00:00Z", value="secret")]
    for role in ("MC", "CoS"):
        result, report = compare(rows, role, "d", EARLY, LATE)
        assert bool(result["at_decision"]["records"]) == (role == "MC")
        assert list(result["at_review"]["records"]) == ["one"]
        assert "secret" not in str(result) + report
        assert result["at_review"]["records"]["one"]["available_at"] == (EARLY if role == "MC" else LATE)


def test_later_original_does_not_erase_disagreement():
    rows = [entry("a"), entry("b", kind="forward", value="other"),
            entry("c", revision="2", available_at=LATE, value="other")]
    result, report = compare(rows, "MC", "d", EARLY, LATE)
    assert "copy disagrees" in report and "1 contested" in report
    assert result["at_decision"]["claims"]["q"]["state"] == "direct"
    assert len(result["at_review"]["claims"]["q"]["versions"]) == 2


@pytest.mark.parametrize("changes", [
    dict(stage="outcome"), dict(stage="authority"), dict(stage="read", scope="delivery"),
    dict(stage="fact"), dict(decision_id="wrong"), dict(stage="unknown"),
])
def test_ambiguous_or_wrong_scope(changes):
    with pytest.raises(ValueError):
        compare([entry("a"), entry("b", **changes)], "MC", "d", EARLY, LATE)


def test_duplicate_excluded_row_and_invalid_dates():
    with pytest.raises(ValueError):
        compare([entry("a"), entry("a", evaluation_allowed=False)], "MC", "d", EARLY, LATE)
    with pytest.raises(ValueError):
        compare([], "MC", "d", LATE, EARLY)


def test_no_invented_decision_time_or_arrival():
    result, report = compare([entry("a"), entry("b", available_at=None)], "MC", "d", "unknown", LATE)
    assert result["at_decision"] is None
    assert "| Alternative | time unknown | 1 direct |" in report
    assert list(result["at_review"]["records"]) == ["a"]


def test_new_evidence_preserves_paths_and_distinguishes_relays():
    rows = [entry("a"), entry("copy", kind="forward", available_at=LATE),
            entry("repeat", available_at=LATE),
            entry("f", claim="fact", stage="fact", available_at=LATE),
            entry("hidden", claim="else", visible_to=["CoS"])]
    result, report = compare(rows, "MC", "d", EARLY, LATE)
    change = result["review_changes"]
    assert change["earlier_alternatives"] == ["q"]
    assert change["new_originals"] == {"fact": ["f"]}
    assert change["later_copies"] == ["copy"]
    assert change["repeated_originals"] == ["repeat"]
    assert "hidden" not in str(change) and "private-words" not in report
    assert compare(rows[::-1], "MC", "d", EARLY, LATE) == (result, report)


def test_new_conflict_and_unknown_cutoff():
    rows = [entry("a"), entry("b", revision="2", value="changed", available_at=LATE)]
    result, report = compare(rows, "MC", "d", EARLY, LATE)
    assert result["review_changes"]["new_disagreements"] == ["q"]
    assert "New disagreements · 1" in report
    assert compare(rows, "MC", "d", "unknown", LATE)[0]["review_changes"] is None


@pytest.mark.parametrize("flag", [
    {"private": True}, {"withdrawn": True}, {"revoked": True}, {"off_record": True},
    {"uat": True}, {"record_mode": "off_record"}, {"privacy_mode": None}, {"revoked": 0},
    {"access_current": False},
])
def test_exclusion_overrides_permission(flag):
    data, report = compare([entry("excluded", **flag)], "MC", "d", EARLY, LATE)
    assert "excluded" not in str(data) + report
    assert data["at_decision"]["records"] == data["at_review"]["records"] == {}


@pytest.mark.parametrize("bad", ["2026-12-29T23:00:00.0000001Z", "2026-12-29T23:00:00,0000001+00:00"])
def test_no_lossy_cutoffs(bad):
    with pytest.raises(ValueError):
        compare([entry("a", available_at=bad)], "MC", "d", EARLY, LATE)
    with pytest.raises(ValueError):
        compare([], "MC", "d", bad, LATE)
