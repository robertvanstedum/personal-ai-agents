"""Operator and lead boundaries in a fresh disposable PostgreSQL cluster only."""
from dataclasses import asdict, replace
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg2
from psycopg2.extras import Json
import pytest

from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_host import PlanningHost
from core.lead_wake.planning_wait import Request

ROOT = os.environ.get('PROBE_ROOT')


@pytest.mark.skipif(not ROOT, reason='requires a new isolated local cluster')
def test_access(tmp_path):
    from core.lead_wake.registration import ReviewAccess
    from native_coordination import planning_reviews as migration, threads, transaction
    root = Path(ROOT).resolve()
    assert root.is_absolute() and root == Path(os.environ['PGHOST'])
    assert (root / 'data/PG_VERSION').is_file()
    owner = f'host={root} dbname=postgres user=owner'

    def query(statement, *params, dsn=owner):
        with transaction(dsn) as cur:
            cur.execute(statement, params or None)
            return cur.fetchone()[0] if cur.description else None

    assert Path(query('SHOW data_directory')).resolve() == root / 'data'
    assert threads.install(owner)
    threads.grant(owner,'staging','chief',{'owner':'person','mc':'agent','cos':'agent'})
    client = threads.Threads('user=chief','staging')
    before = query("SELECT pg_get_functiondef('work_threads.correction_pending(text,uuid,bigint)'::regprocedure)")
    migration.install(owner)
    migration.rollback_empty(owner)
    assert query("SELECT to_regclass('work_threads.review_cost')") is None
    migration.install(owner)
    assert query("SELECT pg_get_functiondef('work_threads.correction_pending(text,uuid,bigint)'::regprocedure)") == before
    with pytest.raises(PermissionError):
        migration.grant_reader(owner,'cos','chief')

    for actor in ('mc','cos'):
        query('CREATE ROLE '+actor+'_review LOGIN')
        migration.grant_reader(owner, actor, actor+'_review')

    migration.rollback_empty(owner)
    assert not query("SELECT has_schema_privilege('cos_review','work_threads','USAGE')")
    assert query("SELECT count(*) FROM work_threads.acts_for WHERE login IN ('mc_review','cos_review')")==0
    migration.install(owner)
    for actor in ('mc','cos'):
        migration.grant_reader(owner, actor, actor+'_review')

    def receipt(wid, op, actual, answer, dsn=owner):
        from hashlib import sha256
        return query("SELECT work_threads.review_receipt('staging',%s,%s,%s,%s)",
                     wid,op,actual,sha256(answer.encode()).digest(),dsn=dsn)

    for actor,other in [('mc','cos'),('cos','mc')]:
        dsn = 'user='+actor+'_review'
        access=ReviewAccess(dsn,'principal',actor)
        req=Request('principal','dev',actor,'chat-'+actor,'task-'+actor,'turn-'+actor,
                    'INIT-2026-0026','PLAN.md','sha256:'+'a'*64)
        wid=client.open('owner',uuid4(),'conversation' if actor=='mc' else 'cos-conversation',req.conversation,'Plan','Read when ready',actor)['work']
        op=access.gate.operation(req,UUID(wid))
        command=str(uuid4())
        head=client.read(wid,'owner')['work']['head']
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            query('UPDATE work_threads.work SET budget_json=NULL',dsn=dsn)
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            query("SELECT work_threads.record_cost('staging',%s,%s,0)",wid,command,dsn=dsn)
        with pytest.raises(psycopg2.Error):
            query("SELECT work_threads.review_page('staging',%s,%s,0)",wid,other,dsn=dsn)
        assert access.page(wid,actor,0) is None
        assert access.execute('reserve_review',wid,actor,command,20,head,op,None)=='unbound'
        query("""INSERT INTO work_threads.planning_grant
              SELECT w.installation,w.id,m.participant,%s,%s,20,w.cap_from,m.from_no
              FROM work_threads.work w JOIN work_threads.member m ON w.id=m.work_id
              WHERE w.id=%s AND m.participant=%s""",op,Json(asdict(req)),wid,actor)
        with pytest.raises(PermissionError):
            access.binding(req)
        query("""UPDATE work_threads.work SET budget_json='{"usd_micros":30}' WHERE id=%s""",wid)
        assert access.binding(req)==(UUID(wid),20)
        assert access.gate.snapshot(UUID(wid))['work']['head']==head
        with pytest.raises(PermissionError):
            access.binding(replace(req,document='other.md'))
        assert ReviewAccess('user='+other+'_review','principal',other).page(wid,other,0) is None

        checked=Event()
        calls=[]
        def read(method,args,*,scope):
            calls.append((method,args,scope))
            checked.set()
            return None
        runtime=SimpleNamespace(principal=req.principal,environment='dev',lead=actor,
                                inbox=Inbox(tmp_path/(actor+'.db'),None))
        host=PlanningHost(runtime, directory=tmp_path,client=SimpleNamespace(planning_initiatives=read),
                          allowed=lambda item:item==req,gate=access.gate,source=None,review=None,
                          result=None,publication=access.publication,ask_number=lambda _:None,access=access)
        host.worker.start()
        try:
            assert checked.wait(5)
        finally:
            host.driver.close()
            host.worker.join(5)
        assert calls==[('read',{'initiative_id':req.initiative,'document':req.document},'personal')]
        assert host.wait.status(req)=='waiting'
        assert access.execute('reserve_review',wid,actor,command,1,head,op,None)=='unbound'
        assert access.execute('reserve_review',wid,actor,command,20,head,op,None)=='reserved'
        assert access.execute('reserve_review',wid,actor,command,20,head,op,None)=='pending'
        if actor=='mc':
            client.stop(wid,'owner',uuid4(),'test')
            assert not access.execute('begin_review',wid,actor,command)
            client.resume(wid,'owner',uuid4(),'test')
            with pytest.raises(PermissionError):
                access.binding(req)
        else:
            assert access.execute('begin_review',wid,actor,command)
            assert not access.execute('begin_review',wid,actor,command)
            with access.publication(wid,actor,op,'answer') as ok:
                assert not ok
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                receipt(wid,op,0,'answer',dsn)
            assert receipt(wid,op,18,'answer')
            assert receipt(wid,op,18,'answer')
            assert not receipt(wid,op,18,'different')
            assert not receipt(wid,op,0,'answer')
            with access.publication(wid,actor,op,'altered') as ok:
                assert not ok
            with access.publication(wid,actor,op,'answer') as ok:
                assert ok
                with pytest.raises(psycopg2.errors.LockNotAvailable):
                    query("SET LOCAL lock_timeout='100ms'; DELETE FROM work_threads.planning_grant WHERE work_id=%s",wid)
            client.stop(wid,'owner',uuid4(),'test')
            assert query("SELECT work_threads.record_cost('staging',%s,%s,18)",wid,command)
            assert query("SELECT actual_micros FROM work_threads.review_cost WHERE work_id=%s",wid)==18
        with access.publication(wid,actor,op,'late answer') as allowed:
            assert not allowed
    with pytest.raises(RuntimeError,match='preserve review evidence'):
        migration.rollback_empty(owner)

    # Exercise the real CoS history, review lane, sqlite journal and work budget
    # together. Only the planning read, task/charter and provider are scripted.
    from core.lead_wake.runtime import Runtime
    from services.helper_seats.spend import Ledger
    from tests.partnership.test_lead_return_publication import rig, send
    from time import monotonic, sleep
    r=rig(tmp_path/'connected')
    cid=r.p['conversation_id']
    req=Request('robert','dev','cos',cid,r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0026','PLAN.md','sha256:'+'c'*64)
    access=ReviewAccess('user=cos_review','robert','cos')
    wid=client.open('owner',uuid4(),'cos-conversation',cid,'Plan','Review plan','cos')['work']
    op=access.gate.operation(req,UUID(wid))
    query("""UPDATE work_threads.work SET budget_json='{"usd_micros":100000}' WHERE id=%s""",wid)
    query("""INSERT INTO work_threads.planning_grant
              SELECT w.installation,w.id,m.participant,%s,%s,50000,w.cap_from,m.from_no
              FROM work_threads.work w JOIN work_threads.member m ON w.id=m.work_id
              WHERE w.id=%s AND m.participant='cos'""",op,Json(asdict(req)),wid)
    ledger=Ledger(tmp_path/'spend',daily_cap=.1)
    task=dict(task_id=req.work,charter_ref='controlled')
    charter=SimpleNamespace(leads=['cos'],scopes=['personal'])
    runtime=Runtime(inbox=r.inbox,reader=SimpleNamespace(get=lambda *_:task),
        committer=None,principal=req.principal,lead='cos',environment='dev',host=r.dest.host,
        reviewer=None,charters=SimpleNamespace(chartered=lambda _:(charter,{'per_task_budget_usd':.1})),
        ledger_for=lambda _:ledger,review_bound=.05,review_reserve=.05)
    visible=Event()
    waiting=Event()
    answers=[]
    source=dict(r.p,charter_ref='controlled')
    del source['id'],source['text']

    def lookup(*args,**kwargs):
        if not visible.is_set():
            waiting.set()
            return None
        return dict(initiative_id=req.initiative,document=req.document,content='Synthetic plan',
                    repository_commit='e'*40,revision=req.revision)

    def produce(request,sha,held,snapshot):
        held.check()
        assert request==req and sha=='e'*40 and snapshot['work']['id']==wid
        assert ledger.spent_today()==pytest.approx(.05)
        reply=dict(source,id='consult:'+signal.wait.publication_id(request,sha),text='Plan reviewed')
        # Simulate trusted accounting independent of the agent login.
        assert receipt(wid,op,42000,reply['text'])
        assert query("SELECT actual_micros FROM work_threads.review_cost WHERE request_id=%s",op)==42000
        answers.append(reply)

    signal=PlanningHost(runtime,directory=tmp_path,client=SimpleNamespace(planning_initiatives=lookup),
        allowed=lambda item:item==req,access=access,gate=access.gate,source=lambda _:source,
        review=produce,result=lambda key:next((a for a in answers if a['id']=='consult:'+key),None),
        publication=access.publication,ask_number=lambda _:None)
    signal.worker.start()
    try:
        assert waiting.wait(5)
        b=r.history.create('Independent')['conversation_id']
        with r.dest.host.execution_lane.hold(blocking=False,conversation_id=b) as held:
            assert held
            r.history.begin(send(b,'t-000000000002'))
            r.history.answer(b,'t-000000000002','Answered B')
        assert r.history.turn(b,'t-000000000002')['reply_text']=='Answered B'
        assert not answers
        visible.set()
        (tmp_path/'refresh').write_bytes(b'refresh\n')
        assert signal.after_pass()
        assert not signal.after_pass()
        deadline=monotonic()+7
        while signal.wait.status(req)!='saved' and monotonic()<deadline:
            sleep(.05)
        assert signal.wait.status(req)=='saved'
    finally:
        signal.driver.close()
        signal.worker.join(5)
    assert len(answers)==1 and r.dest.host.read(answers[0])
    assert len(r.history.turns(cid)['notes'])==1 and not r.history.turns(b)['notes']
    assert query('SELECT count(*) FROM work_threads.review_cost WHERE request_id=%s AND started',op)==1
