from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import threading
import pytest
from tests.partnership.test_planning_studio import setup,commit,git
from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_wait import PlanningWait, Request
from core.lead_wake.planning_host import PlanningHost
from types import SimpleNamespace
from scripts.operations.planning_refresh_notice import emit



from tests.partnership.test_lead_return_publication import rig,send

def exercise(setup,tmp_path,lead,owner,host,packet,inbox,answer_b,second_b):
    repo,svc,call,remote,checkout = setup
    iid = 'INIT-2026-0001'
    seed = tmp_path/'seed'
    (seed/'initiatives/INIT-2026-0001-existing/README.md').write_text('New design')
    commit(seed)
    sha = git(seed,'rev-parse','HEAD')
    # Precompute the requested revision from a disposable local Git tree.
    meta = git(seed,'rev-parse','HEAD:initiatives/INIT-2026-0001-existing/initiative.json')
    from core.canonical_json import digest
    path = 'initiatives/INIT-2026-0001-existing/README.md'
    tree = git(seed,'ls-tree','HEAD',path).split()[:3]
    revision = digest([meta,tree])

    req=Request(owner,'dev',lead,packet['conversation_id'],packet['task_id'],
        packet['source_ref']['id'].split(':')[-1],iid,'README.md',revision,sha)
    observed, ready = threading.Event(), threading.Event()
    def read(seat,args):
        doc = call(seat,'read',args).json
        if doc.get('repository_commit') != sha:
            observed.set()
        return doc

    packet['id']='consult:'+PlanningWait.publication_id(req,sha)
    calls=[]
    def save(request,revision,lane):
        assert request==req and revision==sha
        lane.check()
        calls.append(req.identity)
        host.write(packet)
        host.write(packet)
        assert host.read(packet)
    # This fixture exercises the notice and host path with scripted work.
    # The separate database trial checks the real WorkGate.
    class FixtureGate:
        actor = lead

        def review(self, journal, request, runtime, source, run, *, ask_no):
            assert ask_no == 1 and runtime.host is host
            result = journal._with_admission(request,host,source,run)
            if not result:
                attempted.set()
            return result

        def publish(self, journal, request, target, result, lock):
            assert target is host
            assert journal.reconcile(request,target,result)
            ready.set()

    attempted = threading.Event()
    def lookup(op,args,*,scope):
        assert op == 'read' and scope == 'personal'
        return read(lead,args)

    root = tmp_path/'mirror'
    notice = root/'wake-notice'
    notice.mkdir(parents=True)
    runtime=SimpleNamespace(principal=owner,environment='dev',lead=lead,host=host,inbox=inbox)
    signal=PlanningHost(runtime,directory=notice,client=SimpleNamespace(planning_initiatives=lookup),
                        allowed=lambda r:r==req,gate=FixtureGate(),source=lambda _:packet,
                        review=save,result=lambda _:packet,publication=None,ask_number=lambda _:1)
    driver=signal.driver
    wait=signal.wait
    driver.register(req)
    worker=signal.worker
    worker.start()
    try:
        assert observed.wait(5)
        assert not signal.after_pass()
        assert not ready.is_set()
        answer_b()
        assert not calls
        git(seed,'push',str(remote),'HEAD:main')
        subprocess.run(['bash','scripts/operations/planning_mirror.sh','refresh'],check=True,
            env=dict(os.environ,MINIMOI_PLANNING_ROOT=str(root),MINIMOI_PLANNING_REMOTE=str(remote),MINIMOI_PLANNING_BRANCH='main'))
        assert emit(root)
        assert [p.name for p in notice.iterdir()]==['refresh']
        assert (notice/'refresh').read_bytes()==b'refresh\n'
        with second_b():
            assert signal.after_pass()
            assert attempted.wait(5)
            assert wait.status(req) == 'ready'
            assert not signal.after_pass()
            assert not calls
        # A must resume without another refresh or explicit driver signal.
        assert not signal.after_pass()
        assert ready.wait(5), (revision, call(lead,'read',{'initiative_id':iid}).json.get('revision'))

        assert wait.status(req)=='saved'
        assert host.read(packet)
        assert emit(root)
        assert signal.after_pass()
        assert calls==[req.identity]
    finally:
        driver.close()
        worker.join(5)
    assert not worker.is_alive()
    assert calls==[req.identity]
    assert not list(wait.recover(owner,'dev',lead))

def test_cos_unsplit(setup,tmp_path):
    r=rig(tmp_path)
    host=r.dest.host
    assert not host.execution_lane.split
    b=r.history.create('Independent')['conversation_id']
    def answer_b():
        tid='t-000000000002'
        with host.execution_lane.hold(blocking=False,conversation_id=b) as held:
            assert held
            r.history.begin(send(b,tid))
            r.history.answer(b,tid,'Saved in B')
        assert r.history.turn(b,tid)['reply_text']=='Saved in B'
    @contextmanager
    def second_b():
        tid='t-000000000003'
        with host.execution_lane.hold(blocking=False,conversation_id=b) as held:
            assert held
            r.history.begin(send(b,tid))
            yield
            r.history.answer(b,tid,'Second reply')
        assert [t['reply_text'] for t in r.history.turns(b)['items']] == ['Saved in B','Second reply']

    exercise(setup,tmp_path,'cos','robert',host,r.p,r.inbox,answer_b,second_b)
    assert len(r.history.turns(r.p['conversation_id'])['notes'])==1

"""Run only in a newly created local test database. Never use a deployed DSN."""
import os
from pathlib import Path

import pytest

from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger, LedgerUnavailable

ROOT = os.environ.get("PROBE_ROOT")
SQL = Path.cwd() / "minimoi_portal/guild_ui/sql"


@pytest.mark.skipif(not ROOT, reason="disposable #388 Unix socket required")
def test_mc_unsplit(tmp_path, setup):
    import psycopg2
    assert Path(ROOT).is_absolute() and (Path(ROOT) / "data/PG_VERSION").exists()
    url = f"host={ROOT} dbname=postgres"
    conn = psycopg2.connect(url)
    conn.autocommit = True

    def sql(statement):
        with conn.cursor() as cur:
            cur.execute(statement)
            return cur.fetchall() if cur.description else None

    try:
        assert Path(sql("SHOW data_directory")[0][0]).resolve() == (Path(ROOT) / "data").resolve()
        sql("CREATE SCHEMA guild")
        for file in ("001_floor_b1.sql", "002_board.sql", "003_media.sql", "004_board_place.sql",
                     "005_board_size.sql", "006_agent_reply_size.sql", "007_mc_turn_ledger.sql", "009_mc_lead_review_lane.sql"):
            sql((SQL / file).read_text())
        legacy = TurnLedger(lambda: url)

        a=b=legacy
        assert not a.split
        owner='robert'
        def turn(cid, key):
            return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-"+key)

        from core.lead_wake.hosts import MCHost
        from minimoi_portal.guild_ui.conversations import ConversationStore
        from minimoi_portal.guild_ui.stores import FloorStores, Author, MASTER_CRAFTSMAN
        from minimoi_portal.guild_ui.api import _reply_key

        chats = ConversationStore(str(tmp_path), base_floor="split-test")
        left, _ = chats.create(owner, key="left-chat-12345")
        right, _ = chats.create(owner, key="right-chat-1234")
        assert left["id"] != right["id"]
        floor = FloorStores(lambda: url)
        left_notes = floor.for_floor(left["notes_floor"])
        right_notes = floor.for_floor(right["notes_floor"])
        author = Author(owner, "owner", "Test")
        source = "note-source-123"
        left_notes.add_note(source, "Review the revision when available.", author)
        source_claim = a.admit(**turn(left["id"], source))
        assert a.finish(source_claim.claim, "answered")
        host = MCHost(conversations=chats, floor=floor, ledger=a, principal=owner,
                      environment="dev", access=lambda p: p == owner)
        packet = dict(lead="mc", principal=owner, environment="dev", data_scope="personal",
                      source_ref=dict(store="mc-floor", id=left["id"] + ":" + source, position=1),
                      id="consult:OB-publish-" + "c"*40, text="Revision reviewed.")

        def answer_b(key):
            right_notes.add_note(key, "Check staging.", author)
            admission = b.admit(**turn(right["id"], key))
            assert admission.result == "claimed"
            reply = _reply_key(key)
            right_notes.add_note(reply, "Staging checked.", MASTER_CRAFTSMAN)
            saved = right_notes.get_note(reply)
            assert b.finish(admission.claim, "answered", {"reply_note_id": saved["id"]})
            assert not left_notes.get_note(reply)
            return saved["id"]

        from core.lead_wake.inbox import Inbox

        @contextmanager
        def second_b():
            key = 'note-second-123'
            right_notes.add_note(key, "Check the queue.", author)
            admission = b.admit(**turn(right["id"], key))
            assert admission.result == "claimed"
            yield
            reply = _reply_key(key)
            right_notes.add_note(reply, "Queue checked.", MASTER_CRAFTSMAN)
            saved = right_notes.get_note(reply)
            assert b.finish(admission.claim, "answered", {"reply_note_id": saved["id"]})
            assert not left_notes.get_note(reply)
            assert right_notes.get_note(_reply_key('note-first-123'))["id"] != saved["id"]

        packet.update(task_id='work',conversation_id=left['id'])
        exercise(setup,tmp_path,'mc',owner,host,packet,Inbox(tmp_path/'inbox',None),
                 lambda:answer_b('note-first-123'),second_b)
        assert sql("SELECT count(*) FROM guild.floor_messages WHERE request_id='"+packet['id']+"'") == [(1,)]
    finally:
        conn.close()
