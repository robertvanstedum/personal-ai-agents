"""Check partner interpretation of existing signals. See specs/partner-operational-judgment-p2.md."""
import pytest

from core.mc_tools import host
from core.occurrences import told
from tests.occurrences.test_occurrences import heard, NOW, row


def render(statuses):
    data = {"host": "linux", "memory": {"total_gb": 10, "free_gb": 1},
            "disks": [{"mount": "/data", "free_gb": 3, "total_gb": 4}],
            "containers": [{"name": f"service-{i}", "status": s} for i, s in enumerate(statuses)]}
    return host.words(host.check(data))


def test_priority_and_scope():
    msg = render(["Up 1 hour (healthy)", "Up 1 day (unhealthy)", "Exited (0) 1 hour ago",
                  "Up 2 minutes (Paused)", "Restarting (1) 2 seconds ago", "Dead", "Created", "unknown", "Updating"])
    assert "2 running, 1 stopped, 1 restarting, 1 paused, 1 dead, 1 created, 2 unknown" in msg
    assert msg.index("service-1") < msg.index("service-4") < msg.index("service-0")
    assert "recommending intervention" in msg and "growth rate" in msg and "/data" in msg


def test_partial_inventory():
    assert "collection limit" in render(["Up 1 hour"] * 60)
    assert "collection limit" not in render(["Up 1 hour"] * 59)
    assert "recommending intervention" not in render(["Exited (0)", "unknown", "Up 1 minute (healthy)"])


@pytest.mark.parametrize("reader", ["mc", "cos"])
def test_only_shown_requests_can_prompt_investigation(reader, monkeypatch):
    rows = [row(i+1, request=f"r-{i:024x}", entry="progress", body="x"*420) for i in range(30)]
    waiting = {"rows": rows, "total": len(rows), "oldest": NOW}
    rows[-1]["relations"]["entry"] = "needs_you"
    block, shown = told.compose(reader, waiting, heard(0), NOW)
    assert 30 not in shown and "requested decision" not in block
    rows[0]["relations"]["entry"] = "needs_you"
    first = dict(rows[0], excerpt="urgent")
    one = {"rows": [first], "total": 1, "oldest": NOW}
    block, shown = told.compose(reader, one, heard(0), NOW)
    assert "Check o-1 for a requested decision" in block and "later resolution" in block
    assert ("blocker and practical recovery" if reader == "mc" else "commitments and owner effort") in block
    assert "avoid duplicate" in block and shown == [1]
    full, ids = told.compose(reader, waiting, heard(0), NOW)
    assert len(full) <= told.MAX_CHARS
    monkeypatch.setattr(told, "_attention", lambda *args: "")
    assert ids == told.compose(reader, waiting, heard(0), NOW)[1]


def test_words_in_a_note_cannot_trigger_host_attention():
    note = row(3, source="note", source_id="n", entry="needs_you", body="needs_you")
    block, _ = told.compose("cos", {"rows": [note], "total": 1, "oldest": NOW}, heard(0), NOW)
    assert "requested decision" not in block
