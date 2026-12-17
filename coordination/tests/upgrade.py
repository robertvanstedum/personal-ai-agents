"""Offline migration rehearsal. Uses an empty database with test roles already installed."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg2
from native_coordination import Client, transaction, grant_route
from native_coordination.upgrade import migrate, V1_SHA
from native_coordination.investigation import explain

old = Path("tests/baseline/1.0.0.sql")
assert sha256(old.read_bytes()).hexdigest() == V1_SHA
admin = "user=owner"
actors = ["approver", "chief", "planner", "worker", "checker"]
approver,lead,mc,worker,verifier = [Client("user="+a) for a in actors]
labels = dict(zip(actors,["Owner","CoS","MC","Deferred reviewer","Verifier"]))
rid = str(uuid4())
with transaction(admin) as cur:
    cur.execute(old.read_text())
grant_route(admin,rid,"dev","research",*actors,datetime.now(timezone.utc)+timedelta(hours=1))


def offer():
    work = uuid4()
    lead.apply(work,uuid4(),0,"request",route=rid,brief="Test",conversation="sample",ttl="600")
    mc.apply(work,uuid4(),1,"assign")
    mc.apply(work,uuid4(),2,"offer",route=rid,reason="Reviewer available")
    return work, "Yes "+approver.read(work)["approval"]


pending,confirmation = offer()
active,code = offer()
approver.apply(active,uuid4(),3,"approve",confirmation=code)
pickup = uuid4()
worker.apply(active,pickup,4,"claim")
migrate(admin,old)
try:
    migrate(admin,old)
except ValueError:
    pass
else:
    raise AssertionError("wrong baseline accepted")
assert worker.apply(active,pickup,4,"claim")["replay"]
assert explain(mc.read(active),labels)["performer"]=="unknown"
approver.apply(pending,uuid4(),3,"approve",confirmation=confirmation)
worker.apply(active,uuid4(),5,"return",answer="Done")
verifier.apply(active,uuid4(),6,"verify",digest=sha256(b"Done").hexdigest())
lead.apply(active,uuid4(),7,"accept",reason="Reviewed")
trace=explain(mc.read(active),labels)
assert trace==explain(lead.read(active),labels) and trace["performer"]=="Deferred reviewer"
assert trace["decision"]=="Reviewer available" and trace["evidence"][2]["reference"]==str(active)+"#3"
assert lead.read(active)["history"][4]["command_id"]==str(pickup)
assert "approval" not in trace and "brief" not in trace
for view in (worker.read(active),verifier.read(active),{}):
    try:
        explain(view,labels)
    except PermissionError:
        pass
    else:
        raise AssertionError("history visible")
loop,_=offer()
for i in range(3,10):
    mc.apply(loop,uuid4(),i,"offer",route=rid,reason="Repeated")
saved=approver.read(loop)
try:
    mc.apply(loop,uuid4(),10,"offer",route=rid,reason="Stop")
except psycopg2.errors.RaiseException as exc:
    assert "budget exhausted" in str(exc)
else:
    raise AssertionError("budget exceeded")
assert saved==approver.read(loop)
migrate(admin,old,rollback=True)
assert "command_id" not in lead.read(active)["history"][0]
assert worker.apply(active,pickup,4,"claim")["replay"]
assert worker.apply(pending,uuid4(),4,"claim")["phase"]=="claimed"
migrate(admin,old)
assert lead.read(pending)["phase"]=="claimed"
print("PASS v1 upgrade with outstanding approval and claim, trace, bounded offers, downgrade and re-upgrade")

cid = uuid4()
wid = uuid4()
packet = dict(route=rid, brief="Pending shutdown", conversation="thread", ttl="60")
lead.apply(wid,cid,0,"request",**packet)
from native_coordination import revoke_route
assert revoke_route(admin,rid)
try:
    lead.apply(wid,cid,0,"request",**packet)
except psycopg2.errors.RaiseException:
    pass
else:
    raise AssertionError("lead replay after revocation")
assert lead.read(wid)["blocked"]
stop_id = uuid4()
assert lead.apply(wid,stop_id,1,"stop",reason="disabled")["phase"]=="withdrawn"
assert lead.apply(wid,stop_id,1,"stop",reason="disabled")["replay"]
print("PASS revoked route refuses prior lead command, permits only oversight and stop recovery")
