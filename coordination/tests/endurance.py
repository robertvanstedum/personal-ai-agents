"""Real PostgreSQL, finite synthetic load. Never use with shared data."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4
import json
import os
import shutil
import time

from psycopg2.errors import RaiseException
from native_coordination import Client, grant_route, revoke_route, transaction

assert __debug__
assert Path(os.environ["PGHOST"]).resolve().parent == Path("/tmp").resolve()
assert os.environ["PGDATABASE"] == "load_test"
seconds = int(os.environ.get("REVIEW_SOAK_SECONDS", "300"))
assert 5 <= seconds <= 86400
db = "user=owner"
roles = ["approver","chief","planner","worker","checker"]
owner,lead,planner,worker,checker = [Client("user="+name) for name in roles]
outside = Client("user=stranger")


def grant():
    route = str(uuid4())
    grant_route(db,route,"soak","lab",*roles,datetime.now(timezone.utc)+timedelta(days=2))
    return route


def refuse(actor,*args,**kwargs):
    try:
        actor.apply(*args,**kwargs)
    except RaiseException:
        return
    raise AssertionError("unexpected accepted transition")


def request(work,cid):
    return lead.apply(work,cid,0,"request",conversation=str(work),brief="Assess a sample index.",
                      route=route,ttl="86400")


def review(n):
    work,cmd=uuid4(),uuid4()
    assert not request(work,cmd)["replay"]
    planner.apply(work,uuid4(),1,"assign")
    planner.apply(work,uuid4(),2,"offer",route=route,reason="Configured synthetic cohort")
    assert outside.read(work) is None
    refuse(owner,work,uuid4(),3,"approve",confirmation="Yes K-INVALID")
    owner.apply(work,uuid4(),3,"approve",confirmation="Yes "+owner.read(work)["approval"])
    claim=uuid4()
    worker.apply(work,claim,4,"claim")
    assert worker.apply(work,claim,4,"claim")["replay"]
    answer=f"Review {n} · retain access controls"
    if n%12==0:
        lead.apply(work,uuid4(),5,"stop",reason="Hold sample for investigation")
        refuse(worker,work,uuid4(),6,"return",answer=answer)
        assert lead.read(work)["phase"]=="held"
        return "held"
    worker.apply(work,uuid4(),5,"return",answer=answer)
    digest=sha256(checker.read(work)["answer"].encode()).hexdigest()
    checker.apply(work,uuid4(),6,"verify",digest=digest)
    lead.apply(work,uuid4(),7,"accept",reason="Review checked")
    seen=planner.read(work)
    assert seen["answer"]==answer and seen["phase"]=="accepted" and len(seen["history"])==8
    return "accepted"


from native_coordination import install
install(db)
route=grant()
grant_route(db,str(uuid4()),"soak","other",*roles[:3],"stranger",roles[-1],datetime.now(timezone.utc)+timedelta(days=2))
revoked=grant()
blocked=uuid4()
lead.apply(blocked,uuid4(),0,"request",conversation="blocked",brief="Revoke",route=revoked,ttl="3600")
revoke_route(db,revoked)
refuse(planner,blocked,uuid4(),1,"assign")
start=time.monotonic()
accepted=held=0
longest=0
with ThreadPoolExecutor(6) as pool:
    pair=(uuid4(),uuid4())
    first=list(pool.map(lambda _: request(*pair),range(6)))
    assert sum(not r["replay"] for r in first)==1
    lead.apply(pair[0],uuid4(),1,"stop",reason="End admission race")
    while time.monotonic()-start<seconds and accepted+held<30000:
        assert shutil.disk_usage(os.environ["PGHOST"]).free > 2*1024**3
        batch=time.monotonic()
        offset=accepted+held
        states=list(pool.map(review,range(offset,offset+6)))
        accepted+=states.count("accepted")
        held+=states.count("held")
        elapsed=time.monotonic()-batch
        longest=max(longest,elapsed)
        assert elapsed<60
        if (accepted+held)%60==0:
            print("progress",accepted,held,flush=True)
        time.sleep(max(0,min(max(5,seconds/4500)-elapsed, seconds-(time.monotonic()-start))))
with transaction(db) as c:
    c.execute("SELECT action,count(*) FROM coordination.event GROUP BY action")
    counts=dict(c.fetchall())
    assert counts["request"]==accepted+held+2
    assert counts["claim"]==accepted+held and counts["return"]==counts["verify"]==counts["accept"]==accepted
    assert counts["stop"]==held+1
    c.execute("SELECT count(*) FROM coordination.work WHERE phase='accepted' AND digest IS NULL")
    assert c.fetchone()[0]==0
print("PASS synthetic workload",json.dumps(dict(duration=round(time.monotonic()-start,1),
    accepted=accepted,held=held,max_batch_seconds=round(longest,3),receipts=counts),sort_keys=True))
