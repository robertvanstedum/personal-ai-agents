"""Run only in a newly created local test database. Never use a deployed DSN."""
import os
from pathlib import Path

import pytest

from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger, LedgerUnavailable

ROOT = os.environ.get("PROBE_ROOT")
SQL = Path.cwd() / "minimoi_portal/guild_ui/sql"


@pytest.mark.skipif(not ROOT, reason="disposable #388 Unix socket required")
def test_review_and_interactive_admission(tmp_path, monkeypatch):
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
        up = (SQL / "011_split_admission.sql").read_text()
        down = (SQL / "011_split_admission_down.sql").read_text()
        legacy = TurnLedger(lambda: url)
        from minimoi_portal.guild_ui.services import _turn_ledger
        for key, value in dict(MINIMOI_SPLIT_ADMISSION="1", MINIMOI_ROLE="standby",
                               MINIMOI_ENV="staging", PARTNERSHIP_ENVIRONMENT="dev",
                               MC_HELPER_RETURN="1", MINIMOI_MC_TOOLS_ENV="dev").items():
            monkeypatch.setenv(key, value)
        a, b = (_turn_ledger(lambda: url, None) for _ in range(2))
        assert a.split and b.split
        owner = "disposable"

        def turn(cid, key):
            return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-"+key)

        def review(ledger, cid, source, key):
            return ledger.admit_service_review(principal=owner, conversation_id=cid,
                source_note_request_id=source, operation_id="OB-wake-"+key*40)

        def refused(ddl):
            with pytest.raises(psycopg2.errors.RaiseException):
                sql(ddl)
            sql("ROLLBACK")

        with pytest.raises(LedgerUnavailable):
            b.status(owner)
        origin = legacy.admit(**turn("a", "origin"))
        refused(up)
        assert legacy.finish(origin.claim, "answered")
        sql(up)
        with pytest.raises(LedgerUnavailable):
            legacy.admit(**turn("b", "stale"))
        # A durable wait takes no claim. Finish B before waking A.
        first = b.admit(**turn("b", "b1"))
        assert b.finish(first.claim, "answered")
        task = review(a, "a", "origin", "a")
        assert task.result == "claimed"
        assert review(b, "b", "b1", "b").result == "busy"
        assert a.admit(**turn("a", "same")).result == "busy"
        held = a.enqueue(**turn("a", "same"))
        assert a.claim_queued(owner, held.entry["id"]).result == "busy"
        # No eligible queue head. B can still start directly.
        second = b.admit(**turn("b", "b2"))
        assert second.result == "claimed"
        assert b.admit(**turn("c", "third")).result == "busy"
        snapshot = a.status(owner)
        assert snapshot["running"]["id"] == second.entry["id"]
        assert snapshot["reviewing"]["id"] == task.entry["id"]
        refused(down)
        assert b.finish(second.claim, "answered")
        assert not b.finish(second.claim, "answered")
        q1 = b.enqueue(**turn("b", "b3"))
        q2 = b.enqueue(**turn("b", "b4"), send_now=True)
        assert b.claim_queued(owner, q2.entry["id"]).result == "not_next"
        for row in (q1, q2):
            claim = b.claim_queued(owner, row.entry["id"])
            assert claim.result == "claimed" and b.finish(claim.claim, "answered")
        assert a.finish(task.claim, "not_sent")
        claim = a.claim_queued(owner, held.entry["id"])
        assert a.finish(claim.claim, "answered")
        # Race real database connections. The losing request never gets a claim.
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        ready = Barrier(2)

        def compete(worker, chat):
            ready.wait(timeout=5)
            return worker.admit(**turn(chat, "race-" + chat))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete, worker, cid) for worker, cid in ((a, "a"), (b, "b"))]
            outcomes = [f.result(timeout=8) for f in futures]
        assert sorted(r.result for r in outcomes) == ["busy", "claimed"]
        winner = next(r for r in outcomes if r.result == "claimed")
        # An independent low-level writer cannot bypass either uniqueness rule.
        for cid, kind, index in (("elsewhere", "voice", "mc_one_class_claim"),
                                 (winner.entry["conversation_id"], "lead_review", "mc_one_chat_claim")):
            sql("BEGIN")
            try:
                sql("SET LOCAL minimoi.admission='split_v1'")
                with pytest.raises(psycopg2.errors.UniqueViolation) as denied:
                    with conn.cursor() as cur:
                        cur.execute("INSERT INTO guild.mc_turn_ledger "
                                    "(principal, conversation_id, note_request_id, turn_request_id, kind, "
                                    "state, claim_token, lease_until) VALUES (%s,%s,'cross','cross',%s,"
                                    "'claimed','test',now()+interval '1 minute')", (owner, cid, kind))
                assert denied.value.diag.constraint_name == index
            finally:
                sql("ROLLBACK")
        assert a.finish(winner.claim, "answered")
        # Exercise the actual return host. The lane finishes not_sent. Only the
        # floor note can prove that A received a review after both B replies.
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
        from core.lead_wake.planning_wait import PlanningWait, Request
        req=Request(owner,'dev','mc',left['id'],'work',source,'INIT-2026-0001','README.md','sha256:'+'a'*64)
        packet.update(task_id=req.work,conversation_id=left['id'])
        def reopened():
            return PlanningWait(Inbox(tmp_path/'inbox',None),lambda r:r==req,
                lambda *_:dict(repository_commit='b'*40,revision=req.revision,document=req.document,
                               initiative_id=req.initiative,content='sample'))
        wait=reopened()
        packet['id']='consult:'+wait.publication_id(req,'b'*40)
        assert wait.register(req)=='waiting'
        first_id = answer_b("note-first-123")
        assert reopened().on_change(owner,'dev','mc',req.initiative,req.document)==[req.identity]
        def review(request,sha,lane):
            assert request==req and sha=='b'*40
            assert lane and not host.read(packet)
            assert answer_b("note-second-123") != first_id
            lane.check()
            host.write(packet)
            host.write(packet)
            assert host.read(packet)
        assert reopened()._with_admission(req,host,lambda _:packet,review)
        assert not reopened()._with_admission(req,host,lambda _:packet,review)
        assert reopened().status(req)=='completion_unknown'
        assert not reopened().reconcile(req,host,lambda _:None)
        assert not reopened().reconcile(req,host,lambda _:dict(packet,id="consult:wrong"))
        assert reopened().reconcile(req,host,lambda _:packet)
        assert reopened().reconcile(req,host,lambda _:packet)
        assert reopened().status(req)=='saved'
        assert not right_notes.get_note(packet["id"])
        assert sql("SELECT count(*) FROM guild.floor_messages WHERE request_id='"+packet['id']+"'") == [(1,)]
        # No publication text exists when the source enters the first lane.
        from dataclasses import replace
        from core import durable_files
        later=replace(req,request="note-second-source")
        left_notes.add_note(later.request,"Review another revision.",author)
        turn2=a.admit(**turn(left["id"],later.request))
        assert a.finish(turn2.claim,"answered")
        src=dict(packet,source_ref=dict(store="mc-floor",id=left["id"]+":"+later.request,position=2))
        del src['id'],src['text']
        def again():
            return PlanningWait(Inbox(tmp_path/'inbox',None),lambda r:r==later,
                lambda *_:dict(repository_commit='b'*40,revision=later.revision,document=later.document,
                               initiative_id=later.initiative,content='sample'))
        from types import SimpleNamespace
        from core.lead_wake.runtime import Runtime
        from services.helper_seats.spend import Ledger
        from core.lead_wake import hosts
        assert Path(hosts.__file__).resolve().is_relative_to(Path.cwd().resolve())
        with host.lane('access-check',src) as admission:
            assert admission
            permitted=host.access
            try:
                host.access=lambda _:False
                with pytest.raises(PermissionError):
                    admission.check()
            finally:
                host.access=permitted
        ledger=Ledger(tmp_path/'spend',daily_cap=.05)
        task=dict(task_id=later.work,charter_ref='controlled')
        src['charter_ref']=task['charter_ref']
        charter=SimpleNamespace(leads=['mc'],scopes=['personal'])
        runtime=Runtime(inbox=again().inbox,reader=SimpleNamespace(get=lambda *_:task),
            committer=None,principal=owner,lead='mc',environment='dev',host=host,
            reviewer=None,charters=SimpleNamespace(chartered=lambda _:(charter,{'per_task_budget_usd':.1})),
            ledger_for=lambda _:ledger,review_bound=.05,review_reserve=.05)
        outbox=tmp_path/'outbox.json'
        def produce(request,sha,held,snapshot):
            from tests.partnership.planning_probe.adapter_trial import scripted_turn
            answer=scripted_turn(request,snapshot,['Compare options','Staging only','Preserve “Olá”\nexactly.'],ask_no=ask)
            held.check()
            assert ledger.spent_today()==pytest.approx(.05)
            assert not outbox.exists()
            durable_files.write_doc(outbox,dict(src,id='consult:'+wait.publication_id(request,sha),
                                              text=answer))
        def resolve(op):
            row=durable_files.read_doc(outbox)
            return row if row and row['id']=='consult:'+op else None
        assert again().register(later)=='waiting'
        assert again().observe(later)
        from core.lead_wake.work_gate import WorkGate
        from tests.partnership.planning_probe import trial_db as db
        from tests.partnership.planning_probe.observer import observe
        db.sql(Path(db.__file__).with_name('post_record.sql').read_text())
        from uuid import UUID
        monkeypatch.setenv('MINIMOI_ENV','staging')
        monkeypatch.setenv('MINIMOI_THREAD_RECHECK','1')
        monkeypatch.setenv('MINIMOI_WORK_THREADS','staging')
        db.threads.grant('user=owner','staging','chief',{'cos':'agent'})
        w=db.t.open('owner',db.uuid4(),'chat',str(db.uuid4()),'test','Compare options','cos')['work']
        db.t.member(w,'owner',db.uuid4(),'join','mc')
        db.t.post(w,'owner',db.uuid4(),'note','Staging only')
        db.t.post(w,'mc',db.uuid4(),'note','Exclude non-owner text')
        db.t.post(w,'owner',db.uuid4(),'note','Preserve “Olá”\nexactly.')
        ask=db.t.post(w,'cos',db.uuid4(),'ask','Review this decision',target='mc')['no']
        db.sql("UPDATE work_threads.work SET budget_json=jsonb_build_object('usd_micros',50000) WHERE id=%s",w)
        db.sql("GRANT EXECUTE ON FUNCTION work_threads.release_unstarted(text,uuid,text,uuid) TO mc_probe")
        def execute(name,*args):
            assert name in ('reserve_review','begin_review','release_unstarted')
            return db.sql("SELECT work_threads."+name+"('staging',"+','.join(['%s']*len(args))+")",*args,user='mc_probe')
        gate=WorkGate('mc',lambda _: (UUID(w),50000),execute,db.read_work)
        assert gate.review(again(),later,runtime,lambda _:src,produce,ask_no=ask)
        assert not gate.review(again(),later,runtime,lambda _:src,produce,ask_no=ask)
        assert db.sql('SELECT count(*) FROM work_threads.review_cost WHERE work_id=%s AND started',w)==1
        op=db.sql('SELECT operation FROM work_threads.review_cost WHERE work_id=%s',w)
        assert db.settle(w,op,42000)
        assert db.sql('SELECT sum(actual_micros) FROM work_threads.review_cost WHERE work_id=%s',w)==42000
        assert not again().publish_saved(later,host,lambda _:None)
        assert not again().publish_saved(later,host,resolve)
        assert not gate.publish(again(),later,host,resolve,db.publication)
        command=UUID(gate.operation(later,UUID(w)))
        assert db.t.record_review(w,'mc',ask,ask,command,durable_files.read_doc(outbox)['text'],
                                  'cos','owner',db.uuid4())=='current'
        original=host.write
        writes=[]
        def lost_receipt(packet):
            original(packet)
            writes.append(packet['id'])
            raise ConnectionError('lost publication confirmation')
        with monkeypatch.context() as patch:
            patch.setattr(host,'write',lost_receipt)
            with pytest.raises(ConnectionError):
                gate.publish(again(),later,host,resolve,db.publication)
            assert again().status(later)=='completion_unknown'
            db.t.post(w,'owner',db.uuid4(),'note','A note after the host committed')
            assert observe(gate,again(),later,host,resolve,db.confirm_delivery)=='saved'
            assert db.sql("SELECT work_threads.correct_before_delivery('staging',%s,'cos',%s)",w,str(command),user='chief')=='unchanged'
            assert gate.publish(again(),later,host,resolve,db.publication)
            assert len(writes)==1
        assert again().status(later)=='saved'
        assert not again().publish_saved(later,host,resolve)
        assert not again().start_review(later,runtime,lambda _:src,produce)
        assert host.read(durable_files.read_doc(outbox))
        assert not right_notes.get_note(durable_files.read_doc(outbox)['id'])
        # A later expiry must only cancel dependents in the same chat.
        a.enqueue(**turn("a", "old"))
        a.enqueue(**turn("a", "dependent"))
        b.enqueue(**turn("b", "independent"))
        sql("BEGIN; SET LOCAL minimoi.admission='split_v1'; UPDATE guild.mc_turn_ledger "
            "SET queued_at=now()-interval '2 days' WHERE note_request_id='old'; COMMIT")
        assert [r["note_request_id"] for r in a.status(owner)["queued"]] == ["independent"]
        sql(down)
        assert legacy.status(owner)["queued"][0]["note_request_id"] == "independent"
        with pytest.raises(LedgerUnavailable):
            b.status(owner)
    finally:
        conn.close()
