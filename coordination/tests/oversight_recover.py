"""Check the durable oversight ledger after PostgreSQL crash recovery."""
import json
import os
import sqlite3
from pathlib import Path

from native_coordination import Client
from native_coordination.oversight import sweep

root = Path(os.environ["PGHOST"])
ledger = root / "oversight.sqlite"
work_id = json.loads((root / "oversight-test.json").read_text())["uncertain_work_id"]
with sqlite3.connect(ledger) as db:
    row = db.execute("SELECT attempts,state FROM hold_action WHERE work_id=?", (work_id,)).fetchone()
    assert row == (1, "complete")
    assert db.execute("SELECT count(*) FROM alert WHERE work_id=? AND condition='stalled'", (work_id,)).fetchone()[0] == 1
sweep(Client("user=chief"), ledger, idle_seconds=7200, max_pages=2,
      hold_stalled=False, budget_seconds=30)
print("PASS oversight SQLite alert and exact-command receipt survived PostgreSQL restart")
