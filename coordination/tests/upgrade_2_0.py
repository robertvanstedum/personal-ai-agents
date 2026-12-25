"""Upgrade an installed 2.0.0 to this version and back. Empty database, test roles installed."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from native_coordination import Client, grant_route, transaction
from native_coordination.upgrade import migrate, script

admin, old = "user=owner", Path("tests/baseline/2.0.0.sql")
owner, lead, coord, worker = [Client("user=" + a) for a in ("approver", "chief", "planner", "worker")]
rid = str(uuid4())
with transaction(admin) as cur:
    cur.execute(old.read_text())
grant_route(admin, rid, "dev", "research", "approver", "chief", "planner", "worker", "checker",
            datetime.now(timezone.utc) + timedelta(hours=1))
work = str(uuid4())
lead.apply(work, uuid4(), 0, "request", route=rid, brief="Before the upgrade", conversation="sample", ttl="600")
coord.apply(work, uuid4(), 1, "assign")
coord.apply(work, uuid4(), 2, "offer", route=rid, reason="Available")
owner.apply(work, uuid4(), 3, "add", text="Written under 2.0")
code = owner.read(work)["approval"]
migrate(admin, old)
assert owner.read(work)["approval"] == code and "Written under 2.0" in lead.read(work)["brief"]
assert all("occurred" in e for e in lead.read(work)["history"])
migrate(admin, old, rollback=True)                       # 2.0 reads what this version writes, so rollback stays open
assert all("occurred" not in e for e in lead.read(work)["history"])
migrate(admin, old)
owner.apply(work, uuid4(), lead.read(work)["revision"], "approve", confirmation="Yes " + owner.read(work)["approval"])
worker.apply(work, uuid4(), lead.read(work)["revision"], "claim", at=datetime.now(timezone.utc).isoformat())
migrate(admin, old, rollback=True)
assert lead.read(work)["phase"] == "claimed"
print("PASS 2.0 upgrade keeps work and approvals; rollback to 2.0 and forward again")

# The psql form of the same step: it refuses the wrong starting version and otherwise does what migrate does.
def run(text):
    with transaction(admin) as cur:
        cur.execute(text)


try:
    run(script(old))                       # the database is on 2.0 now, so upgrading it is right
    run(script(old))                       # and a second run finds the newer functions
except Exception as exc:
    assert "Wrong version" in str(exc), exc
else:
    raise AssertionError("a second upgrade must be refused")
assert all("occurred" in e for e in lead.read(work)["history"])
run(script(old, rollback=True))
assert all("occurred" not in e for e in lead.read(work)["history"])
run(script(old))
assert lead.read(work)["phase"] == "claimed"
print("PASS the psql script upgrades, refuses a second run and rolls back")
