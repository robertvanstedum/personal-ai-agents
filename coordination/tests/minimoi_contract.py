"""Offline integration with MiniMoi's actual token resolver and schema validator."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import uuid4

from adapters.minimoi import ReviewRoute, Seat
from native_coordination import Client, grant_route
from services.partnership_tasks.auth import Bindings, token_sha256

rid = uuid4()
grant_route("user=owner", rid, "integration", "personal", "approver", "chief", "planner",
            "worker", "checker", datetime.now(timezone.utc)+timedelta(hours=1))
seats, records = [], []
for name,login,actions in [
    ("principal","approver",["read","approve"]), ("cos","chief",["request","accept","read","stop"]),
    ("mc","planner",["assign","offer","read"]), ("worker-a","worker",["claim","read","return"]),
    ("auditor","checker",["read","verify"])]:
    origin = "owner_session" if name=="principal" else "agent"
    seats.append(Seat("bind-"+name,name,origin,Client("user="+login),frozenset(actions)))
    records.append(dict(binding_id="bind-"+name,token_sha256=token_sha256("synthetic-"+name),
                        seat=name,principal="principal",environment="synthetic",origin=origin,
                        scopes=["personal"],read_scopes=["personal"],operations=["task.transition"]))
adapter = ReviewRoute(route=rid,bindings=lambda: Bindings(records),seats=seats,
    environment="synthetic",principal="principal",scope="personal",
    permitted=lambda b,c,w,a: c=="thread-a")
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
code=call("principal","read")["approval"]
call("principal","approve",3,confirmation="Yes "+code)
call("worker-a","claim",4)
call("worker-a","return",5,answer="Keep source permissions separate.")
result=call("auditor","read")
call("auditor","verify",6,digest=sha256(result["answer"].encode()).hexdigest())
call("cos","accept",7,reason="Addresses access")
view=call("mc","read")
assert view==call("cos","read") and view["phase"]=="accepted" and view["conversation"]=="thread-a"
records[2]["revoked_at"]="2026-01-01T00:00:00Z"
denied("mc","read")
print("PASS MiniMoi Bindings, conversation restriction, separate owner, revocation, 8-step review")
