"""Upgrade an installed 2.1.0 to this version and back, by script and by migrate. Empty database, test roles installed."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg2
from native_coordination import Client, grant_route, transaction
from native_coordination.upgrade import migrate, script

admin, old = "user=owner", Path("tests/baseline/2.1.0.sql")
owner, lead, coord = [Client("user=" + a) for a in ("approver", "chief", "planner")]
rid = str(uuid4())


def run(text):
    with transaction(admin) as cur:
        cur.execute(text)


def offered():
    work = str(uuid4())
    lead.apply(work, uuid4(), 0, "request", route=rid, brief="Sample", conversation="sample", ttl="600")
    coord.apply(work, uuid4(), 1, "assign")
    coord.apply(work, uuid4(), 2, "offer", route=rid, reason="Available")
    return work


def stop(work):
    lead.apply(work, uuid4(), 3, "stop", reason="Enough", picked="yes")
    return lead.read(work)["phase"]


run(old.read_text())
grant_route(admin, rid, "dev", "research", "approver", "chief", "planner", "worker", "checker",
            datetime.now(timezone.utc) + timedelta(hours=1))
before = offered()
code = owner.read(before)["approval"]
run(script(old))
assert owner.read(before)["approval"] == code and stop(before) == "held"
try:
    run(script(old))
except Exception as exc:
    assert "Wrong version" in str(exc), exc
else:
    raise AssertionError("a second upgrade must be refused")
run(script(old, rollback=True))
assert lead.read(before)["phase"] == "held"
try:
    stop(offered())
except psycopg2.errors.RaiseException as exc:
    assert "unexpected fields" in str(exc)
else:
    raise AssertionError("2.1.0 does not take the field")
migrate(admin, old)
assert stop(offered()) == "held"
migrate(admin, old, rollback=True)
migrate(admin, old)
print("PASS 2.1.0 upgrades by script or migrate, keeps work and approvals, and rolls back")
