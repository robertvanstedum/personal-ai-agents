"""Offline integration with MiniMoi's actual token resolver and schema validator."""
from datetime import datetime, timedelta, timezone
from adapters.verify import verify_one
from uuid import uuid4

from adapters.directory import assemble
from native_coordination.investigation import explain
from copy import deepcopy
from native_coordination import Client, grant_route
from services.partnership_tasks.auth import Bindings, token_sha256

rid = uuid4()
grant_route("user=owner", rid, "integration", "personal", "approver", "chief", "planner",
            "worker", "checker", datetime.now(timezone.utc)+timedelta(hours=1))
records = []
clients = {}
config = dict(route=str(rid),environment="synthetic",principal="principal",scope="personal",seats={})
roles = iter([("approver","human","interactive"),("lead","cloud","interactive"),
              ("coordinator","cloud","interactive"),("reviewer","local","deferred"),
              ("verifier","python","always_on")])
for name,login in [
    ("principal","approver"), ("cos","chief"),
    ("mc","planner"), ("worker-a","worker"),
    ("auditor","checker")]:
    origin = "owner_session" if name=="principal" else "agent"
    role,kind,mode = next(roles)
    clients[login] = Client("user="+login)
    config["seats"][role] = dict(binding="bind-"+name,seat=name,origin=origin,login=login,
                                 kind=kind,mode=mode,label="Test "+role)
    records.append(dict(binding_id="bind-"+name,token_sha256=token_sha256("synthetic-"+name),
                        seat=name,principal="principal",environment="synthetic",origin=origin,
                        scopes=["personal"],read_scopes=["personal"],operations=["task.transition"]))
allowed={"thread-a"}
def build(settings):
    return assemble(settings,current_bindings=lambda: Bindings(records),clients=clients,
                    permitted=lambda b,c,w,a: c in allowed)
adapter,labels=build(config)
for key,value in (("login","chief"),("binding","bind-cos"),("mode","free"),("origin","owner_session")):
    bad=deepcopy(config)
    bad["seats"]["reviewer"][key]=value
    try:
        build(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("unauthorized configuration")
request = uuid4()


def call(name,action,revision=None,thread="thread-a",**body):
    return adapter.execute("synthetic-"+name,thread,request,action,
                           command=uuid4(),revision=revision,**body)


def denied(*args,**kwargs):
    try:
        call(*args,**kwargs)
    except PermissionError:
        return
    raise AssertionError("Expected denial")


assert Bindings(records).resolve("synthetic-principal","2026-12-14T00:00:00Z").is_owner
assert not Bindings(records).resolve("synthetic-cos","2026-12-14T00:00:00Z").is_owner
call("cos","request",0,brief="Review the research catalogue",ttl="300")
call("mc","assign",1)
call("mc","offer",2,reason="Preferred reviewer unavailable")
denied("cos","approve",3)
denied("unknown","read")
denied("mc","read",thread="thread-b")
assert call("cos","read")["approval"] is None and call("mc","read")["approval"] is None
allowed.clear()
denied("mc","read")
denied("principal","read")
allowed.add("thread-a")
code=call("principal","read")["approval"]
call("principal","approve",3,confirmation="Yes "+code)
call("worker-a","claim",4)
call("worker-a","return",5,answer="Keep source permissions separate.")
result=call("auditor","read")
assert verify_one(adapter,"synthetic-auditor","thread-a",request)["status"]=="verified"
assert verify_one(adapter,"synthetic-auditor","thread-a",request)["status"]=="unavailable"
print("PASS bounded verifier through MiniMoi host permissions and no second verification")
call("cos","accept",7,reason="Addresses access")
view=call("mc","read")
assert view==call("cos","read") and view["phase"]=="accepted" and view["conversation"]=="thread-a"
assert explain(view,labels)["performer"]=="Test reviewer"
assert explain(view,labels)["decision"]=="Preferred reviewer unavailable"
print("PASS configuration, approval masking, conversation access withdrawn and regranted, who/why")
records[2]["revoked_at"]="2026-01-01T00:00:00Z"
denied("mc","read")
print("PASS MiniMoi Bindings, conversation restriction, separate owner, revocation, 8-step review")
