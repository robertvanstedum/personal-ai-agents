import os
import sys
from pathlib import Path
from uuid import uuid4
from datetime import datetime, timedelta, timezone
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
import time

import psycopg2
from psycopg2 import sql
import subprocess
from runpy import run_path
from native_coordination import Client, grant_route, install, revoke_route, transaction

if not __debug__:
    raise RuntimeError("Run with assertions enabled")
root = Path(os.environ["PGHOST"])
assert root.resolve().parent == Path("/tmp").resolve() and root.name.startswith("nc43.")
admin = "user=owner"
owner, lead, coord, reviewer, alternate, verifier, outsider = [
    Client("user="+name) for name in ("approver","chief","planner","worker","second","checker","stranger")]
artifact = root / "pending.json"


def refuse(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except psycopg2.errors.RaiseException:
        return
    raise AssertionError("Expected a refused transition")


def route(worker="worker", domain="design"):
    rid = str(uuid4())
    grant_route(admin, rid, "test", domain, "approver", "chief", "planner", worker, "checker",
                datetime.now(timezone.utc) + timedelta(hours=2))
    return rid


def offered(rid, **extra):
    wid = str(uuid4())
    lead.apply(wid,uuid4(),0,"request",route=rid,ttl="3600",
               brief="Review this index",conversation="private thread",**extra)
    coord.apply(wid,uuid4(),1,"assign")
    coord.apply(wid,uuid4(),2,"offer",route=rid,reason="Available for deferred review")
    return wid


def approve(wid):
    item = owner.read(wid)
    return owner.apply(wid,uuid4(),item["revision"],"approve",confirmation="Yes "+item["approval"])


def finish(wid, rev, actor):
    answer = "Separate topic tags. Preserve source access."
    actor.apply(wid,uuid4(),rev,"return",answer=answer)
    assert actor.read(wid) is None
    checked = verifier.read(wid)
    assert set(checked) == {"id","revision","phase","deadline","answer","digest"}
    refuse(verifier.apply,wid,uuid4(),rev+1,"verify",digest="bad")
    digest = hashlib.sha256(checked["answer"].encode()).hexdigest()
    verifier.apply(wid,uuid4(),rev+1,"verify",digest=digest)
    lead.apply(wid,uuid4(),rev+2,"accept",reason="Substance checked")
    assert lead.read(wid)["digest"] == digest and coord.read(wid)["phase"]=="accepted"


if len(sys.argv)>1:
    wid,cid,blocked = json.loads(artifact.read_text())
    assert reviewer.apply(wid,cid,4,"claim")["replay"]
    assert reviewer.read(wid)["phase"]=="claimed"
    refuse(reviewer.apply,blocked,uuid4(),4,"claim")
    finish(wid,5,reviewer)
    assert [x["action"] for x in lead.read(wid)["history"]]==[
        "request","assign","offer","approve","claim","return","verify","accept"]
    print("PASS crash recovery, replay, revoked twin, verified return and acceptance")
    assert len(lead.inbox())==100
    items=lead.inbox()+lead.inbox(lead.inbox()[-1]["id"])
    assert len(items)==108 and len({row["id"] for row in items})==108
    assert sum(row["blocked"] for row in items)==2
    assert not reviewer.inbox()
    print("PASS two-page 108-item oversight inbox with held and revoked work")
    sys.exit(0)

install(admin)
with transaction(admin) as cur:
    for name in ("approver","chief","planner","worker","second","checker","stranger"):
        cur.execute("CREATE ROLE "+name+" LOGIN")
r = route()
other = route("second")
foreign = route("second","other")
route("stranger")
with transaction("user=worker") as cur:
    cur.execute("""SELECT count(*) FROM pg_proc WHERE pronamespace='coordination'::regnamespace
        AND has_function_privilege(current_user, oid, 'EXECUTE')""")
    assert cur.fetchone()[0] == 3
    cur.execute("SELECT has_table_privilege(current_user,'coordination.work','SELECT')")
    assert not cur.fetchone()[0]
refuse(lead.apply, uuid4(),uuid4(),0,"request",route=r,ttl="0",brief="late",conversation="test")
wid = offered(r)
assert coord.read(wid)["approval"] is None
assert outsider.read(wid) is None and not outsider.inbox()
assert reviewer.read(wid) is None
try:
    with transaction("user=worker") as c:
        c.execute("SELECT * FROM coordination.work")
except psycopg2.errors.InsufficientPrivilege:
    pass
else:
    raise AssertionError("direct access")
assert lead.read(wid)["approval"] is None
code = owner.read(wid)["approval"]
refuse(lead.apply,wid,uuid4(),3,"approve",confirmation="Yes "+code)
refuse(owner.apply,wid,uuid4(),3,"approve",confirmation="Yes "+code,recipient="second")
refuse(coord.apply,wid,uuid4(),3,"approve",confirmation="Yes "+code)
refuse(owner.apply,wid,uuid4(),3,"approve",confirmation="Yes K-wrong")
refuse(coord.apply,wid,uuid4(),3,"offer",route=foreign,reason="other domain")
approve(wid)
coord.apply(wid,uuid4(),4,"offer",route=other,reason="Chosen alternative after outage")
refuse(owner.apply,wid,uuid4(),5,"approve",confirmation="Yes "+code)
approve(wid)
refuse(reviewer.apply,wid,uuid4(),4,"claim")
assert not reviewer.inbox() and alternate.inbox()[0]["id"]==wid
def race(_):
    try:
        return alternate.apply(wid,uuid4(),6,"claim")["phase"]
    except psycopg2.errors.RaiseException:
        return "denied"
with ThreadPoolExecutor(8) as pool:
    assert list(pool.map(race,range(16))).count("claimed")==1
assert set(alternate.read(wid)) == {"id","revision","phase","deadline","brief"}
assert verifier.read(wid) is None and reviewer.read(wid) is None
finish(wid,7,alternate)
assert lead.read(wid)["history"][6]["actor"]=="second"
print("PASS permissions, cross-domain denial, changed recipient, fresh approval, 16 racing claims")
pinned=offered(r,pin="worker")
refuse(coord.apply,pinned,uuid4(),3,"offer",route=other,reason="disallowed")
withdraw=uuid4()
lead.apply(pinned,withdraw,3,"stop",reason="cancel")
assert lead.apply(pinned,withdraw,3,"stop",reason="cancel")["replay"]
refuse(lead.apply,pinned,withdraw,3,"stop",reason="changed")
short_id=uuid4()
lead.apply(short_id,uuid4(),0,"request",route=r,ttl="1",brief="expires",conversation="test")
delayed=offered(r,delay="2")
approve(delayed)
assert not reviewer.inbox()
refuse(reviewer.apply,delayed,uuid4(),4,"claim")
time.sleep(2.1)
refuse(coord.apply,short_id,uuid4(),1,"assign")
assert lead.read(short_id)["blocked"]
lead.apply(short_id,uuid4(),1,"stop",reason="deadline passed")
print("PASS explicit function grants, direct table denial, expiry and oversight")
reviewer.apply(delayed,uuid4(),4,"claim")
assert lead.apply(delayed,uuid4(),5,"stop",reason="check target")["phase"]=="held"
refuse(reviewer.apply,delayed,uuid4(),6,"return",answer="late")
print("PASS pinned recipient, withdrawal retry, altered command, timer and late return")
sample = run_path("examples/review.py")["exercise"](owner,lead,coord,reviewer,verifier,r)
assert sample["phase"]=="accepted"
def bridge(user, payload):
    return json.loads(subprocess.check_output([sys.executable, "-m", "native_coordination"],
        input=json.dumps(payload).encode(),env=dict(os.environ,PGUSER=user)))
assert bridge("chief",dict(operation="read",work=sample["id"]))["phase"]=="accepted"
assert bridge("stranger",dict(operation="read",work=sample["id"])) is None
assert not bridge("worker",dict(operation="inbox"))
print("PASS synthetic consumer, role projections and separate-process JSON reads")
def open_one(i):
    wid=str(uuid4())
    lead.apply(wid,uuid4(),0,"request",route=r,ttl="3600",brief=f"Review {i}",conversation="batch")
    return wid

with ThreadPoolExecutor(8) as pool:
    assert len(set(pool.map(open_one,range(105))))==105
assert len(coord.inbox())==100
cold=route()
stopped=offered(cold)
approve(stopped)
reviewer.apply(stopped,uuid4(),4,"claim")
assert revoke_route(admin,cold)
assert reviewer.read(stopped) is None
refuse(reviewer.apply,stopped,uuid4(),5,"return",answer="stale authority")
lead.apply(stopped,uuid4(),5,"stop",reason="withdrawn access")
assert lead.read(stopped)["phase"]=="held"
print("PASS 105 concurrent admissions and revocation after pickup")
pending=offered(r)
approve(pending)
dead=route()
blocked=offered(dead)
approve(blocked)
assert revoke_route(admin,dead)
assert lead.read(blocked)["blocked"]
assert not coord.read(blocked)
assert [x["id"] for x in reviewer.inbox()]==[pending]
cid=str(uuid4())
artifact.write_text(json.dumps([pending,cid,blocked]))
reviewer.apply(pending,cid,4,"claim")
