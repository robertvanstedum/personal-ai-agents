"""Upgrade an installed 1.1.0rc1 to 2.0 and back. Empty database, test roles installed."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from native_coordination import Client, grant_route, transaction
from native_coordination.upgrade import migrate

admin, old = "user=owner", Path("tests/baseline/1.1.0rc1.sql")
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
code = owner.read(work)["approval"]
migrate(admin, old)
assert owner.read(work)["approval"] == code and lead.read(work)["brief"] == "Before the upgrade"
migrate(admin, old, rollback=True)
assert "piece" not in lead.read(work)
migrate(admin, old)
owner.apply(work, uuid4(), 3, "add", text="Added under 2.0")
try:
    migrate(admin, old, rollback=True)
except ValueError:
    pass
else:
    raise AssertionError("rollback must refuse once 2.0 data exists")
assert "Added under 2.0" in lead.read(work)["brief"]
print("PASS 1.1 upgrade keeps an outstanding offer; rollback works until 2.0 data exists, then refuses")

# 1.1 kept an answer only on the row. Returning it for correction after the upgrade must not destroy it.
with transaction(admin) as cur:
    cur.execute("DROP SCHEMA coordination CASCADE")
    cur.execute(old.read_text())
checker = Client("user=checker")
grant_route(admin, rid, "dev", "research", "approver", "chief", "planner", "worker", "checker",
            datetime.now(timezone.utc) + timedelta(hours=1))
kept = str(uuid4())
lead.apply(kept, uuid4(), 0, "request", route=rid, brief="Answer me", conversation="sample", ttl="600")
coord.apply(kept, uuid4(), 1, "assign")
coord.apply(kept, uuid4(), 2, "offer", route=rid, reason="Available")
owner.apply(kept, uuid4(), 3, "approve", confirmation="Yes " + owner.read(kept)["approval"])
worker.apply(kept, uuid4(), 4, "claim")
worker.apply(kept, uuid4(), 5, "return", answer="The 1.1 answer")
checker.apply(kept, uuid4(), 6, "verify", digest=checker.read(kept)["digest"])
migrate(admin, old)
lead.apply(kept, uuid4(), 7, "send_back", reason="Incomplete")
assert [e["answer"] for e in lead.read(kept)["history"] if "answer" in e] == ["The 1.1 answer"]
print("PASS an answer recorded under 1.1 stays in history after upgrade and correction")
