"""Exercise the thread and relay against a fresh PostgreSQL probe only."""
from pathlib import Path
import os
import json
import tempfile
import psycopg2
from core.agent_requests import ledger
from core.supervision.relay import Relay
from minimoi_portal.guild_ui import agent_ask, work_threads as wt
from native_coordination import threads as threads

if not __debug__ or not os.environ.get("PROBE_ROOT"):
    raise RuntimeError("run only with a disposable probe")
home = Path(os.environ["PROBE_ROOT"]).resolve()
if str(home) != os.environ.get("PGHOST") or not (home / "data/PG_VERSION").exists():
    raise RuntimeError("disposable socket required")
with psycopg2.connect("user=owner") as conn:
    with conn.cursor() as cur:
        cur.execute("SHOW data_directory")
        if Path(cur.fetchone()[0]).resolve() != home / "data":
            raise RuntimeError("wrong database")
conn.close()
threads.install("user=owner")
threads.grant("user=owner", "staging", "chief", {"owner":"person", "mc":"agent", "codex":"agent"})
tmp = Path(tempfile.mkdtemp(dir=home))
root = str(tmp/"ledger")
settings = tmp/"work.json"
settings.write_text(json.dumps(dict(seats=dict(approver="user=approver",lead="user=chief",coordinator="user=planner",verifier="user=checker"),recipients=dict(codex=dict(route="x",reviewer="user=worker",label="Codex")))))
os.environ.update(MINIMOI_ENV="staging",MINIMOI_THREAD_RECHECK="1",MINIMOI_HANDOFF_WORK_CONFIG=str(settings), MINIMOI_HANDOFF_13="1", MINIMOI_WORK_THREADS="staging")
svc = agent_ask.AskService(root)
svc.link_base = "/guild-next"
ledger.arm(root, "codex")
# An authenticated recipient choice in a second turn must reach the transport.
from minimoi_portal.guild_ui.mc_tools_wiring import AgentAsker
os.environ.update(MINIMOI_CARD_READS="1", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai",
                  MINIMOI_MC_TOOLS_ENV="dev", MINIMOI_MC_TOOLS_PRINCIPAL="robert")
question = "Can you remind me why we deffered Kafka?"
choice = "Yes, ask Codex, it might have some better context"
offer = "Do you want me to ask Codex or Claude Code to check the planning files for Kafka? Say which one."
cid = "c-101010101010"
def earlier(chat, turn, after):
    assert (chat, turn, after) == (cid, "pick", 0)
    return [dict(who="robert", author_kind="owner", record_mode="on_record", text=question),
            dict(who="master_craftsman", author_kind="agent", record_mode="on_record", text=offer)]
adapter = AgentAsker(svc, earlier)
payload, refusal = adapter.admit(cid, "pick", choice, ["codex"])
assert payload == question and refusal is None
for _ in range(2):
    made, _words = adapter(cid, payload, "pick", ["codex"])
    assert made[0]["ok"]
    wt.tick(root, send=True)
rid = made[0]["request_id"]
pulled = Relay(root).pull()
assert [m["request_id"] for m in pulled] == [rid] and pulled[0]["to"] == "codex"
assert question in ledger.read_attachment(root, rid) and offer not in ledger.read_attachment(root, rid)
assert question in ledger.load(root, rid)["request"]["action"]
ledger.receipt(root, rid, "codex")
ledger.result(root, rid, "codex", "Spec 54 chose direct delivery first.")
wt.tick(root, send=False)
msgs = wt.client().read(wt.find(cid), "owner")["messages"]
assert [m["body"] for m in msgs if m["kind"] == "ask"] == [question]
assert len([m for m in msgs if m["kind"] == "answer"]) == 1
print("PASS owner selection, exact question, one Codex relay request and one answer")

store=wt.client()
# Stop after pickup. A result can arrive in the agent ledger before the work resumes.
from minimoi_portal.guild_ui import mc_wake
import time
cid = "c-222222222222"
rid = svc.ask({"id": cid}, {"text": question}, "e22-owner", ["codex"])[0]["request_id"]
wt.tick(root, send=True)
assert any(r["request_id"] == rid for r in Relay(root).pull())
Relay(root).ack([rid])
ledger.receipt(root, rid, "codex")
assert wt.stop(svc, cid, "e22-stop")["running"] == ["Codex"]
marker = "E22 held report"
ledger.result(root, rid, "codex", marker)
work = wt.find(cid)


def e22_delivery():
    wt.tick(root, send=True)
    reports = [m for m in store.read(work, "owner")["messages"] if m["kind"] == "answer"]
    wakes = [i for i in mc_wake.request_items(root, time.time()) if i.conversation_id == cid]
    return len(reports), len(wakes), marker in svc.status_block(cid, teach=False)[0]


assert e22_delivery() == (0, 0, False)
assert wt.resume(cid, "e22-resume")["state"] == "open"
assert e22_delivery() == e22_delivery() == (1, 1, True)
print("PASS E22 picked up, stopped, held thread and chat, resumed once")

# Native thread mode bypasses saved cards. A reply must resume the exact ask.
cid = "c-121212121212"
original = "Which environment is the birch-673 fixture for?"
rid = svc.ask({"id":cid},{"text":original},"birch-owner",["codex"])[0]["request_id"]
wt.tick(root,send=True)
ledger.receipt(root,rid,"codex")
ledger.needs_you(root,rid,"codex","Which environment?")
wt.tick(root,send=True)
event = ledger.load(root,rid)["needs_you"]["event_id"]
from minimoi_portal.guild_ui.handoff_continuity import reply_id
child = reply_id(rid,event,"codex")
from minimoi_portal.guild_ui.agent_ask import _outstanding
before_reply = ledger.for_conversation(root,cid)
assert svc.outstanding(cid) == 1
shown = [dict(who="codex",author_kind="agent",record_mode="on_record",request_id=f"reqnu-{rid}-{event}")]
adapter=AgentAsker(svc,lambda *_:shown)
reply="Reply to Codex on the same birch-673 work thread with my exact answer: Staging only."
def allowed(words=reply,recipient="codex"):
    return adapter.admit(cid,"birch-answer",words,[recipient])[0]
assert allowed()==reply and not allowed(recipient="claude-code")
for bad in ("Staging only.","Do not "+reply,reply.replace("birch","maple"),reply+" Ask Grok.",'>'+reply,reply.replace('Staging only.', 'send files.')):
    assert not allowed(bad), bad
shown[0]["who"]="claude_code"
assert not allowed()
shown[0]["who"]="codex"
work=wt.find(cid)
store.stop(work,"owner",wt.key("stop",cid),"Check stop")
assert not allowed() and not ledger.load(root,child)
store.resume(work,"owner",wt.key("resume",cid))
for _ in range(2):
    made,_=adapter(cid,reply,"birch-answer",["codex"])
    assert made[0]["request_id"]==child
for _ in range(2):
    wt.tick(root,send=True)
assert not allowed()
linked=ledger.read_attachment(root,child)
assert linked.count(reply)==1 and original in linked
assert any(r["request_id"]==child for r in Relay(root).pull())
assert _outstanding(root, before_reply) == 1
assert svc.outstanding(cid) == 1
# Branch the fixture before closing the parent. A second question supersedes
# the first even when its earlier child has already returned.
import shutil
with tempfile.TemporaryDirectory() as tmp:
    branch = shutil.copytree(root, Path(tmp)/"branch")
    ledger.receipt(branch,child,"codex")
    ledger.result(branch,child,"codex","Staging")
    assert _outstanding(branch, ledger.for_conversation(branch,cid)) == 0
    ledger.needs_you(branch,rid,"codex","Which colour?")
    assert wt._current(branch,rid)[0] == rid
    assert _outstanding(branch, ledger.for_conversation(branch,cid)) == 1
ledger.result(root,rid,"codex","Late parent report")
wt.tick(root,send=True)
assert not any(m["kind"]=="answer" for m in store.read(work,"owner")["messages"])
ledger.receipt(root,child,"codex")
ledger.result(root,child,"codex","Staging")
assert svc.outstanding(cid) == 0
assert _outstanding(root, before_reply + [ledger.load(root, child)]) == 0
for _ in range(2):
    wt.tick(root,send=True)
messages=store.read(work,"owner")["messages"]
ask,=[m for m in messages if m["kind"]=="ask"]
answer,=[m for m in messages if m["kind"]=="answer"]
assert answer["reply_no"]==ask["no"] and answer["body"]=="Staging"
assert not any(r["work"]==str(work) for r in store.pending("mc"))
print("PASS linked owner reply, Stop, duplicate retry, exact input and one native answer")

first = "Why did we choose to leave Kafka out?"
note = "Compare only the staging design."
for index, (late, cap) in enumerate(((False, False), (True, False), (True, True), (False, True))):
    cid = "c-aaaaaaaaaaa" + str(index)
    rid = svc.ask({"id":cid},{"text":first},"owner-"+cid,["codex"])[0]["request_id"]
    assert rid
    def clarify():
        for _ in range(2):
            wt.mirror(cid,note,"clarify-"+cid)
    if not late:
        clarify()
    wt.tick(root,send=True)
    assert any(r["request_id"]==rid for r in Relay(root).pull())
    text = ledger.read_attachment(root,rid)
    assert first in text and text.count(note)==int(not late)
    ledger.receipt(root,rid,"codex")
    if late:
        clarify()
    if cap:
        store=wt.client()
        work=wt.find(cid)
        for i in range(19):
            store.post(work,"codex",wt.key("cap",cid,str(i)),"note",f"progress {i}")
    ledger.result(root,rid,"codex",("Prior answer" + "x"*15988) if late else "Correct answer")
    for _ in range(2):
        wt.tick(root,send=True)
    store=wt.client()
    work=wt.find(cid)
    if cap:
        view=store.read(work,"owner")
        print("Cap outcome",view["work"]["state"],view["messages"][-1]["kind"])
        assert view["work"]["state"]=="stopped"
        assert not store.pending("mc")
        if not late:
            assert sum(m["body"]=="Correct answer" for m in view["messages"])==1
            store.resume(work,"owner",wt.key("resume",cid))
    if cap and late:
        assert sum("Prior answer" in m["body"] for m in view["messages"])==1
        try:
            store.conclude(work,"owner",wt.key("held",cid),yes=True,words="Premature")
        except threads.Refused as exc:
            assert exc.code=="invalid"
        else:
            raise AssertionError("closed during cap recovery")
        store.resume(work,"owner",wt.key("resume",cid))
        for i in range(19):
            store.post(work,"codex",wt.key("second",cid,str(i)),"note",f"progress {i}")
        wt.tick(root,send=True)
        assert store.read(work,"owner")["work"]["state"]=="stopped"
        store.resume(work,"owner",wt.key("resume-again",cid))
        wt.tick(root,send=True)
        wt.tick(root,send=True)
    if late:
        (pending,)=store.pending("mc")
        assert pending["work"]==str(work)
        try:
            store.conclude(work,"owner",wt.key("early",cid),yes=True,words="Premature")
        except threads.Refused as exc:
            assert exc.code=="invalid"
        else:
            raise AssertionError("closed on stale answer")
        follow=wt.request_id(str(work),pending["no"],"codex")
        assert follow!=rid and ledger.load(root,follow)
        text=ledger.read_attachment(root,follow)
        assert text.count(note)==1 and first in text and "Outdated answer" in text
        ledger.receipt(root,follow,"codex")
        ledger.result(root,follow,"codex","Correct answer")
        wt.tick(root,send=True)
        wt.tick(root,send=True)
    assert not store.pending("mc")
    messages=store.read(work,"owner")["messages"]
    assert sum(m["kind"]=="ask" for m in messages)==1+int(late)
    if late:
        assert sum("Prior answer" in m["body"] for m in messages)==1
    assert sum(m["body"]=="Correct answer" for m in messages)==1
    store.conclude(work,"owner",wt.key("done",cid),yes=True,words="Verified")
    print("PASS", "after" if late else "before", "pickup, linked answer and conclusion")

# Failure to mirror never stores another copy of the note. Retry resolves the
# original under the current owner and refuses reassigned conversations.
from types import SimpleNamespace
from unittest.mock import patch
from minimoi_portal.guild_ui import jobs_api, api
cid="c-a111b222c333"
rid=svc.ask({"id":cid},{"text":first},"recovery",["codex"])[0]["request_id"]
owner="synthetic"
os.environ["MINIMOI_MC_TOOLS_PRINCIPAL"]=owner
original=dict(who=owner, author_kind="owner", request_id="update", text=note)
warnings=[]
with patch.object(agent_ask,"service",return_value=svc), patch.object(wt,"mirror",side_effect=ConnectionError):
    assert jobs_api.make_hook(None,{"id":cid},owner,original,"update",[],warnings=warnings) is None
assert warnings and "will retry" in warnings[0]
(marker,)=Path(wt._mirror_folder(root)).glob("*.json")
assert note not in marker.read_text()
assert wt.dispatch(root)==[]
with patch.object(api,"_conversations",return_value=SimpleNamespace(get=lambda c,p,**kw:{"id":c})), \
     patch.object(api,"_conv_floor",return_value=SimpleNamespace(get_note=lambda n:original)):
    original["who"]="someone else"
    wt.tick(root,send=True)
    assert marker.exists() and not ledger.load(root,rid)
    original["who"]=owner
    wt.tick(root,send=True)
    assert not marker.exists()
    assert ledger.read_attachment(root,rid).count(note)==1
print("PASS failed mirror warns, preserves note reference, checks ownership and blocks stale dispatch")

# A linked progress note on its own is not a correction.
cid="c-123456789abc"
svc.ask({"id":cid},{"text":first},"progress",["codex"])
work=wt.find(cid)
ask=next(m["no"] for m in store.read(work,"owner")["messages"] if m["kind"]=="ask")
store.post(work,"codex",wt.key("ordinary",cid),"note","Working",reply_no=ask)
store.conclude(work,"owner",wt.key("ordinary-close",cid),yes=True,words="No longer needed")
print("PASS ordinary linked note does not bar an owner conclusion")
