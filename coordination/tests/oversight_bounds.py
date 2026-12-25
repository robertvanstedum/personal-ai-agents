"""Deterministic sweep boundaries, independent of host scheduler speed."""
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID

import psycopg2
from native_coordination import oversight


class Lead:
    def __init__(self, size):
        self.items = {UUID(int=i): dict(id=str(UUID(int=i)), phase="claimed", revision=1,
                                         history=[{"at": "2000-01-01T00:00:00+00:00"}])
                      for i in range(1, size + 1)}
        self.reads = []
        self.calls = []
        self.clock = 0

    def inbox(self, after):
        return [row for row in self.items.values() if not after or row["id"] > str(after)]

    def read(self, key):
        self.reads.append(key.int)
        if len(self.reads) == 1:
            self.clock += 2
        return self.items[key]

    def apply(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        raise psycopg2.OperationalError("simulated interruption")


with TemporaryDirectory() as directory:
    path = Path(directory) / "cursor"
    lead = Lead(3)
    with patch.object(oversight.time, "monotonic", lambda: lead.clock):
        oversight.sweep(lead, path, budget_seconds=1)
        assert lead.reads == [1]
        oversight.sweep(lead, path, budget_seconds=1)
        assert lead.reads == [1, 2, 3]
    path = Path(directory) / "holds"
    lead = Lead(1)
    oversight.sweep(lead, path, hold_stalled=True)
    assert not lead.calls
    with sqlite3.connect(path) as db:
        db.execute("UPDATE alert SET created_at='2000-01-01T00:00:00+00:00'")
    for expected in [1, 2, 2, 2]:
        oversight.sweep(lead, path, hold_stalled=True)
        assert len(lead.calls) == expected
    assert lead.calls[0] == lead.calls[1]
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT attempts,state FROM hold_action").fetchall() == [(2, "unresolved")]
print("PASS mid-page resume without skips and exact two-send ceiling with unresolved readback")
