"""Real-PostgreSQL checks for the bounded oversight module."""
import contextlib
import fcntl
import io
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg2
from native_coordination import Client, grant_route, transaction
from native_coordination.oversight import sweep

root = Path(os.environ["PGHOST"])
assert os.environ["PGDATABASE"] == "oversight_test"
assert __debug__ and root.resolve().parent == Path("/tmp").resolve() and root.name.startswith("nc43.")
admin = "user=owner"
lead = Client("user=chief")
coordinator = Client("user=planner")
approver = Client("user=approver")
reviewer = Client("user=worker")

# Prepare a real claimed job whose event time is old. It remains within deadline.
route_id = str(uuid4())
grant_route(admin, route_id, "test", "hardening", "approver", "chief", "planner",
            "worker", "checker", datetime.now(timezone.utc) + timedelta(hours=2))
work_id = str(uuid4())
lead.apply(work_id, uuid4(), 0, "request", route=route_id, ttl="3600",
          brief="Synthetic oversight case", conversation="synthetic")
coordinator.apply(work_id, uuid4(), 1, "assign")
coordinator.apply(work_id, uuid4(), 2, "offer", route=route_id, reason="test")
code = approver.read(work_id)["approval"]
approver.apply(work_id, uuid4(), 3, "approve", confirmation="Yes " + code)
reviewer.apply(work_id, uuid4(), 4, "claim")
with transaction(admin) as cur:
    cur.execute("UPDATE coordination.event SET recorded=clock_timestamp()-interval '2 hours' WHERE work_id=%s", (work_id,))

ledger = root / "oversight.sqlite"
output = io.StringIO()
def begin_pass():
    if ledger.exists():
        with sqlite3.connect(ledger) as db:
            db.execute("UPDATE sweep_state SET cursor=NULL")
def warn_first(wid):
    begin_pass()
    sweep(lead, ledger, idle_seconds=60, max_pages=3, hold_stalled=True, max_holds=1)
    assert lead.read(wid)["phase"] == "claimed"
    with sqlite3.connect(ledger) as db:
        assert db.execute("SELECT count(*) FROM hold_action WHERE work_id=?",(wid,)).fetchone()[0]==0
        db.execute("UPDATE alert SET created_at='2000-01-01T00:00:00+00:00' WHERE work_id=?",(wid,))

with contextlib.redirect_stdout(output):
    warn_first(work_id)
    sweep(lead, ledger, idle_seconds=60, max_pages=2, hold_stalled=True,
          max_holds=1, budget_seconds=60)
lines = [json.loads(line) for line in output.getvalue().splitlines()]
types = [line["type"] for line in lines]
assert types.index("oversight_alert") < types.index("oversight_hold_attempt") < types.index("oversight_hold_result")
assert lead.read(work_id)["phase"] == "held"
with sqlite3.connect(ledger) as db:
    action = db.execute("SELECT attempts,state FROM hold_action WHERE work_id=?", (work_id,)).fetchone()
    assert action == (1, "complete")
    assert db.execute("SELECT count(*) FROM alert WHERE work_id=? AND condition='stalled'", (work_id,)).fetchone()[0] == 1

# Simulate a lost acknowledgment after PostgreSQL commits the stop. The next
# pass must match the durable command_id and reconcile without issuing another stop.
uncertain_id = str(uuid4())
lead.apply(uncertain_id, uuid4(), 0, "request", route=route_id, ttl="3600",
          brief="Synthetic lost-ack case", conversation="synthetic")
coordinator.apply(uncertain_id, uuid4(), 1, "assign")
coordinator.apply(uncertain_id, uuid4(), 2, "offer", route=route_id, reason="test")
uncertain_code = approver.read(uncertain_id)["approval"]
approver.apply(uncertain_id, uuid4(), 3, "approve", confirmation="Yes " + uncertain_code)
reviewer.apply(uncertain_id, uuid4(), 4, "claim")
with transaction(admin) as cur:
    cur.execute("UPDATE coordination.event SET recorded=clock_timestamp()-interval '2 hours' WHERE work_id=%s", (uncertain_id,))

class LostAckClient:
    def __getattr__(self, name):
        return getattr(lead, name)

    def apply(self, *args, **kwargs):
        result = lead.apply(*args, **kwargs)
        if args[3] == "stop":
            raise psycopg2.OperationalError("simulated lost acknowledgment after commit")
        return result

with contextlib.redirect_stdout(io.StringIO()):
    warn_first(uncertain_id)
    sweep(LostAckClient(), ledger, idle_seconds=60, max_pages=2, hold_stalled=True,
          max_holds=1, budget_seconds=60)
with contextlib.redirect_stdout(out := io.StringIO()):
    sweep(lead, ledger, idle_seconds=60, max_pages=2, hold_stalled=True,
          max_holds=1, budget_seconds=60)
assert any(json.loads(line)["type"] == "oversight_hold_reconciled" for line in out.getvalue().splitlines())
assert lead.read(uncertain_id)["phase"] == "held"
assert sum(event["action"] == "stop" for event in lead.read(uncertain_id)["history"]) == 1
with sqlite3.connect(ledger) as db:
    assert db.execute("SELECT attempts,state FROM hold_action WHERE work_id=?", (uncertain_id,)).fetchone() == (1, "complete")
    db.commit()
(root / "oversight-test.json").write_text(json.dumps({"uncertain_work_id": uncertain_id}))
begin_pass()
# Baseline recovery fixture includes one revoked route. It must be visible to the lead inbox.
_, _, blocked_id = json.loads((root / "pending.json").read_text())
with contextlib.redirect_stdout(io.StringIO()):
    sweep(lead, ledger, idle_seconds=7200, max_pages=2, hold_stalled=False, budget_seconds=60)
with sqlite3.connect(ledger) as db:
    assert db.execute("SELECT count(*) FROM alert WHERE work_id=? AND condition='route_revoked_or_expired'",
                      (blocked_id,)).fetchone()[0] == 1
    before = db.execute("SELECT count(*) FROM alert").fetchone()[0]
# Repeat an observe pass: conditions at the same revision are deduplicated durably.
with contextlib.redirect_stdout(io.StringIO()):
    sweep(lead, ledger, idle_seconds=7200, max_pages=2, hold_stalled=False, budget_seconds=60)
with sqlite3.connect(ledger) as db:
    assert db.execute("SELECT count(*) FROM alert").fetchone()[0] == before
# A due time in the future is not a stalled queued assignment.
future_route = str(uuid4())
grant_route(admin, future_route, "test", "hardening", "approver", "chief", "planner",
            "worker", "checker", datetime.now(timezone.utc) + timedelta(hours=2))
future_id = str(uuid4())
lead.apply(future_id, uuid4(), 0, "request", route=future_route, ttl="3600", delay="1800",
          brief="Synthetic scheduled case", conversation="synthetic")
coordinator.apply(future_id, uuid4(), 1, "assign")
coordinator.apply(future_id, uuid4(), 2, "offer", route=future_route, reason="test")
future_code = approver.read(future_id)["approval"]
approver.apply(future_id, uuid4(), 3, "approve", confirmation="Yes " + future_code)
with transaction(admin) as cur:
    cur.execute("UPDATE coordination.event SET recorded=clock_timestamp()-interval '2 hours' WHERE work_id=%s", (future_id,))
with sqlite3.connect(ledger) as db:
    db.execute("INSERT INTO sweep_state(name,cursor) VALUES('lead',NULL) "
               "ON CONFLICT(name) DO UPDATE SET cursor=NULL")
out = io.StringIO()
with contextlib.redirect_stdout(out):
    sweep(lead, ledger, idle_seconds=60, max_pages=2, hold_stalled=False, budget_seconds=60)
with sqlite3.connect(ledger) as db:
    assert db.execute("SELECT count(*) FROM alert WHERE work_id=? AND condition='stalled'", (future_id,)).fetchone()[0] == 0
# A one-page cap resumes from the prior UUID cursor and resets only at end-of-inbox.
with contextlib.redirect_stdout(io.StringIO()):
    sweep(lead, ledger, idle_seconds=7200, max_pages=1, hold_stalled=False, budget_seconds=60)
with sqlite3.connect(ledger) as db:
    first_cursor = db.execute("SELECT cursor FROM sweep_state WHERE name='lead'").fetchone()[0]
assert first_cursor is not None
with contextlib.redirect_stdout(io.StringIO()):
    sweep(lead, ledger, idle_seconds=7200, max_pages=1, hold_stalled=False, budget_seconds=60)
with sqlite3.connect(ledger) as db:
    assert db.execute("SELECT cursor FROM sweep_state WHERE name='lead'").fetchone()[0] is None
# Concurrent invocations sharing a ledger fail closed instead of duplicating work.
lock = open(str(ledger) + ".lock", "a+b")
fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
try:
    try:
        sweep(lead, ledger, max_pages=1, budget_seconds=5)
    except RuntimeError as exc:
        assert "another oversight sweep" in str(exc)
    else:
        raise AssertionError("concurrent ledger ownership was not rejected")
finally:
    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    lock.close()
print("PASS oversight alert-before-hold, held-state control, revocation detection and durable deduplication")

if len(os.sys.argv) > 1 and os.sys.argv[1] == "soak":
    duration = int(os.environ.get("OVERSIGHT_SOAK_SECONDS", "180"))
    if not 120 <= duration <= 240:
        raise ValueError("soak must be bounded to 120-240 seconds")
    start = time.monotonic()
    count = 0
    errors = 0
    while time.monotonic() - start < duration:
        pass_start = time.monotonic()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                sweep(lead, ledger, idle_seconds=7200, max_pages=1, hold_stalled=False,
                      max_holds=0, budget_seconds=30)
        except Exception:
            errors += 1
        count += 1
        time.sleep(max(0, min(8, duration - (time.monotonic() - start)) - (time.monotonic() - pass_start)))
    with sqlite3.connect(ledger) as db:
        alert_count = db.execute("SELECT count(*) FROM alert").fetchone()[0]
        action_count = db.execute("SELECT count(*) FROM hold_action").fetchone()[0]
    evidence = {"duration_seconds": round(time.monotonic() - start, 1), "sweeps": count,
                "errors": errors, "alerts": alert_count, "hold_actions": action_count,
                "ledger_bytes": ledger.stat().st_size}
    (root / "oversight-soak.json").write_text(json.dumps(evidence, indent=2) + "\n")
    assert errors == 0 and count >= 10 and evidence["duration_seconds"] >= 120
    print("PASS bounded oversight soak " + json.dumps(evidence, sort_keys=True))
