"""Reuse the reviewed effort fixtures. See specs/partner-work-review-p2.md."""
import pytest

from scripts.partner_learning import periods
from scripts.partner_learning.history import encode
from tests.partner_learning.test_effort_replica import packet, item
from tests.partner_learning.test_tutor import invoke


def test_windows(tmp_path, monkeypatch):
    data = packet()
    first, last = data["days"]
    for day in (27,28):
        data["days"].append(dict(first, day=f"2026-12-{day}",events=[item(day,0),item(day,1,"repeat")]))
    result, _ = periods.compare(encode(data))
    assert result["comparison"] == "lower observed effort"
    assert result["before"]["per_100"] == 100 and result["after"]["per_100"] == 25
    tmp_path.chmod(0o700)
    path = tmp_path / "input.json"
    path.write_bytes(encode(data))
    invoke(tmp_path,monkeypatch,"compare-periods",path)
    assert "lower observed effort" in next(tmp_path.glob("*.md")).read_text()
    first["events"][0]["wrong"] = True
    assert periods.compare(encode(data))[0]["comparison"] == "review adverse outcome rate"
    last["internal_checked"] = False
    assert periods.compare(encode(data))[0]["comparison"] == "partial coverage"
    first["events"][0]["private"] = True
    with pytest.raises(ValueError):
        periods.compare(encode(data))



def test_gap():
    data = packet()
    for day in (26,28):
        data["days"].append(dict(data["days"][0], day=f"2026-12-{day}",events=[item(day,0)]))
    report, _ = periods.compare(encode(data))
    assert report["comparison"] == "missing days"
    assert report["before"]["per_100"] is None
    assert report["before"]["coverage"] == "partial"
