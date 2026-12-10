"""Only disposable native PG fixture DSN; no application connection settings."""
from dataclasses import replace
import json
import os
from pathlib import Path
from uuid import uuid4
from datetime import datetime,timedelta,timezone
from core.minimoi_actions.grants import GrantDefinition
import pytest
import psycopg2
from jsonschema import Draft202012Validator
from services.partnership_tasks.agent_work_pg import CurrentPin
from services.partnership_tasks.agent_work_pg_observer import PostgresObserver
from services.partnership_tasks.agent_work_sources import Scope,TaskAnchor,AdmissionAnchor,AncestorAnchor
from services.partnership_tasks.agent_work_journal import Unavailable
from services.partnership_tasks.agent_work_view import schema

BASE=Path(__file__).resolve().parents[2]
DSN=os.environ.get('AGENT_WORK_TEST_DSN','')
pytestmark=pytest.mark.skipif(not DSN,reason='requires guarded disposable PG fixture')

@pytest.fixture
def pg():
    # Refuse arbitrary live/service DSNs even when environment variable is set.
    fields=psycopg2.extensions.parse_dsn(DSN)
    assert fields['host'].startswith('/private/tmp/board-pg-') and fields['dbname']=='board_synthetic'
    c=psycopg2.connect(DSN);c.autocommit=True
    with c.cursor() as cur:
        cur.execute('DROP SCHEMA IF EXISTS guild CASCADE; CREATE SCHEMA guild')
        for rel in ['core/minimoi_actions/sql/004_action_receipts.sql','core/minimoi_actions/sql/005_action_grants.sql',
                    'core/minimoi_actions/sql/007_installation_authority.sql',
                    'core/mc_delegation_dispatcher/sql/001_delegations.sql','core/mc_delegation_dispatcher/sql/002_host_runtime_v2.sql',
                    'core/mc_delegation_dispatcher/sql/003_task_fences.sql']:
            cur.execute((BASE/rel).read_text())
        cur.execute((BASE/'core/minimoi_actions/sql/010_scoped_controls.sql').read_text())
    epoch=str(uuid4());scope=Scope('fixture','dev',epoch,'principal',('personal',))
    pin=CurrentPin(lambda:psycopg2.connect(DSN),installation=scope.installation,environment=scope.environment,epoch=epoch,principal=scope.principal)
    with c.cursor() as cur:
        cur.execute('INSERT INTO guild.mc_installations VALUES (%s,%s,%s,false)',('fixture','dev',epoch))
        cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (%s,%s,%s)',('fixture','dev',epoch))
    observer=PostgresObserver(pin,installation_visibility=lambda s:'personal')
    task=TaskAnchor('TK-test-0001',1,0,None,'personal','sha256:'+'a'*64,(),(),True)
    admission=AdmissionAnchor(task.task_id,'OB-test-0001','card-test-1','sha256:'+'b'*64,0,'personal')
    yield c,scope,pin,observer,task,admission
    c.close()


def seed(pg,count=1,state='queued'):
    c,s,_,_,t,a=pg;grant=str(uuid4());ids=[]
    expires=datetime.now(timezone.utc)+timedelta(hours=1)
    definition=GrantDefinition(grant,s.principal,s.environment,a.card_id,('turn',),('authority',),'policy','delegate.build',1,('c'*64,),100,expires,work_id=a.card_id)
    with c.cursor() as cur:
        cur.execute('INSERT INTO guild.mc_action_grants(grant_id,principal_id,environment,definition,definition_digest,expires_at,max_operations) VALUES (%s,%s,%s,%s,%s,%s,100)',(grant,s.principal,s.environment,definition.encoded,definition.digest,expires))
        cur.execute('INSERT INTO guild.mc_grant_epochs VALUES (%s,%s,%s,%s)',(grant,s.installation,s.environment,s.epoch))
        cur.execute('INSERT INTO guild.mc_task_operations(principal,environment,operation_id,kind,task_id,digest,fence,card_id,applied) VALUES (%s,%s,%s,\'admit_bundle\',%s,%s,%s,%s,true)',(s.principal,s.environment,a.operation_id,t.task_id,a.bundle_digest,0,a.card_id))
        for i in range(count):
            rid=str(uuid4());ids.append(rid)
            cur.execute('''INSERT INTO guild.mc_delegations(request_id,job_id,principal_id,environment,actor,scope,repository,ref,brief,cost_cap_usd,deadline,card_id,grant_id,state,generation)
                VALUES (%s,%s,%s,%s,'codex','build','disposable','local','SECRET never exported',1,clock_timestamp()+interval '1 hour',%s,%s,%s,3)''',
                (rid,'job-'+rid,s.principal,s.environment,a.card_id,grant,state))
    return grant,ids


def observe(pg,kind='attempts',tasks=None,admissions=None):
    _,s,_,o,t,a=pg
    return o.read(kind,s,'sha256:'+'d'*64,(t,) if tasks is None else tasks,(a,) if admissions is None else admissions)


def control(pg,kind='task',desired='stopped',issuer=None,epoch=None):
    c,s,_,_,t,_=pg;rid=str(uuid4());issuer=issuer or s.principal;epoch=epoch or s.epoch
    target=s.installation if kind=='installation' else t.task_id if kind in ('task','subtree') else 'worker-seat'
    rec=dict(request_id=rid,scope=dict(kind=kind,id=target),version=1,desired=desired,restore_epoch=epoch)
    with c.cursor() as cur:
        cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (%s,%s,%s) ON CONFLICT DO NOTHING',(s.installation,s.environment,epoch))
        cur.execute('INSERT INTO guild.mc_scoped_controls(installation,environment,principal_id,scope_kind,scope_id,version,desired,request_id) VALUES (%s,%s,%s,%s,%s,1,%s,%s)',(s.installation,s.environment,'*' if kind=='installation' else s.principal,kind,target,desired,rid))
        cur.execute('INSERT INTO guild.mc_scoped_control_requests VALUES (%s,%s,%s,%s,%s,%s,%s)',(s.installation,s.environment,issuer,rid,epoch,'e'*64,json.dumps(rec)))
    return rid


def test_current_pin_quarantine_and_readonly(pg):
    c,s,p,*_=pg
    assert p(s) # quarantine permits observation, never execution
    assert not p(replace(s,epoch=str(uuid4()))) and not p(replace(s,principal='other'))
    with pytest.raises(psycopg2.errors.ReadOnlySqlTransaction):
        with p.transaction(s) as cur:cur.execute("UPDATE guild.mc_installations SET active=true")
    with c.cursor() as cur:
        cur.execute('SELECT active FROM guild.mc_installations');assert cur.fetchone()==(False,)


def test_final_pin_rotation_rejected(pg):
    c,s,p,*_=pg
    with pytest.raises(Unavailable):
        with p.transaction(s):
            with c.cursor() as cur:cur.execute('UPDATE guild.mc_installations SET restore_epoch=%s',(str(uuid4()),))


@pytest.mark.parametrize('state',['proposed','interrupted','timed_out','output_limit','refused','cancelled','completed'])
def test_attempt_exact_state_current_generation(pg,state):
    seed(pg,state=state);o=observe(pg);r=o.records[0]
    assert o.coverage=='current_delegation_rows' and r['state']==r['reason']==state
    assert r['generation']==3 and r['generation_semantics']=='current_delegation_lease_generation'
    assert r['accepted'] and r['accepted_semantics']=='durable_admission'
    assert 'SECRET' not in json.dumps(o.records)


@pytest.mark.parametrize('state,lease,stop,shown,reason',[
    ('running','1 minute',False,'running','running'),('running','-1 second',False,'lapsed','lapsed'),('claimed',None,False,'lapsed','lapsed'),
    ('running','1 minute',True,'running','stop_requested'),('running','-1 second',True,'lapsed','stop_requested'),
    ('cancelled','-1 second',True,'cancelled','cancelled'),('queued',None,False,'queued','queued')])
def test_attempt_past_its_lease_or_asked_to_stop_is_not_shown_as_running(pg,state,lease,stop,shown,reason):
    seed(pg)
    with pg[0].cursor() as cur:
        cur.execute('UPDATE guild.mc_delegations SET state=%s,lease_until=clock_timestamp()+%s::interval,cancel_requested=%s',(state,lease,stop))
    r=observe(pg).records[0];assert (r['state'],r['reason'])==(shown,reason)
    Draft202012Validator(schema('seat-health')['$defs']['attempts']).validate(r)     # one record it refuses hides them all


@pytest.mark.parametrize('field',['epoch','principal','installation','digest','fence','missing_grant','missing_attempt'])
def test_provenance_gap_never_hidden(pg,field):
    grant,ids=seed(pg);c=pg[0]
    with c.cursor() as cur:
        if field=='epoch':
            epoch=str(uuid4());cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (\'fixture\',\'dev\',%s)',(epoch,));cur.execute('UPDATE guild.mc_grant_epochs SET restore_epoch=%s',(epoch,))
        elif field=='installation':
            cur.execute('INSERT INTO guild.mc_installations VALUES (\'other\',\'dev\',%s,false)',(pg[1].epoch,));cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (\'other\',\'dev\',%s)',(pg[1].epoch,));cur.execute("UPDATE guild.mc_grant_epochs SET installation='other'")
        elif field=='principal':cur.execute("UPDATE guild.mc_action_grants SET principal_id='other'")
        elif field=='digest':cur.execute("UPDATE guild.mc_task_operations SET digest='substituted'")
        elif field=='fence':cur.execute('UPDATE guild.mc_task_operations SET fence=7')
        elif field=='missing_grant':cur.execute('UPDATE guild.mc_delegations SET grant_id=NULL')
        else:cur.execute('DELETE FROM guild.mc_delegations')
    with pytest.raises(Unavailable):observe(pg)


@pytest.mark.parametrize('count',[200,201])
def test_candidate_bounds_no_truncation(pg,count):
    seed(pg,count=count)
    if count==201:
        with pytest.raises(Unavailable,match='bounds'):observe(pg)
    else:assert len(observe(pg).records)==200


def test_absent_admission_empty_and_ambiguous_anchor_refused(pg):
    assert observe(pg).records==()
    seed(pg);a=pg[-1]
    with pytest.raises(Unavailable):observe(pg,admissions=(a,replace(a,operation_id='OB-other-0001')))


def test_revocation_is_history_not_authority(pg):
    seed(pg)
    with pg[0].cursor() as cur:cur.execute("UPDATE guild.mc_action_grants SET revoked_at=clock_timestamp()")
    assert len(observe(pg).records)==1


@pytest.mark.parametrize('desired',['stopped','enabled'])
def test_controls_preserve_desired_historical_epoch(pg,desired):
    old=str(uuid4());control(pg,desired=desired,epoch=old)
    o=observe(pg,'controls');r=o.records[0]
    assert o.coverage=='current_desired_controls' and r['desired']==desired and r['command_restore_epoch']==old
    assert r['recorded']['state']=='confirmed' and r['effects_blocked']['state']=='unknown'


def test_installation_visibility_and_foreign_issuer(pg):
    control(pg,kind='installation',issuer='other-owner')
    r=observe(pg,'controls').records[0]
    assert r['desired']=='stopped' and r['command_restore_epoch'] is None and r['recorded']['receipt_ref'] is None
    pg[3].installation_visibility=lambda s:None
    with pytest.raises(Unavailable):observe(pg,'controls')


def test_seat_control_prevents_false_complete(pg):
    control(pg,kind='seat')
    with pytest.raises(Unavailable,match='seat'):observe(pg,'controls')


def test_child_subtree_join_and_other_task_not_leaked(pg):
    control(pg,kind='subtree');t=pg[-2]
    child=replace(t,task_id='TK-child-0001',ancestors=(AncestorAnchor(t.task_id,t.data_scope,t.revision,t.fence_generation),))
    assert len(observe(pg,'controls',tasks=(child,)).records)==1
    unrelated=replace(t,task_id='TK-other-0001')
    assert observe(pg,'controls',tasks=(unrelated,)).records==()


def test_receipt_substitution_rejected(pg):
    control(pg)
    with pg[0].cursor() as cur:cur.execute("UPDATE guild.mc_scoped_control_requests SET receipt=jsonb_set(receipt,'{desired}','\"enabled\"')")
    with pytest.raises(Unavailable,match='receipt'):observe(pg,'controls')


def test_no_writes_and_unsupported_sources_unknown(pg):
    seed(pg);control(pg)
    def snapshot():
        with pg[0].cursor() as cur:
            result=[]
            for table in ['mc_delegations','mc_task_operations','mc_action_grants','mc_grant_epochs','mc_scoped_controls','mc_scoped_control_requests','mc_installations']:
                cur.execute('SELECT row_to_json(t)::text FROM guild.'+table+' t ORDER BY 1');result+=cur.fetchall()
            return result
    before=snapshot();observe(pg);observe(pg,'controls');assert snapshot()==before
    with pytest.raises(Unavailable):observe(pg,'effects')


@pytest.mark.parametrize('kind,bad',[('set_fence',False),('admit_bundle',True),('admit_bundle',False)])
def test_unapplied_placeholder_must_match_admission(pg,kind,bad):
    c,s,_,_,_,a=pg
    with c.cursor() as cur:
        cur.execute('INSERT INTO guild.mc_task_operations(principal,environment,operation_id,kind,task_id) VALUES (%s,%s,%s,%s,%s)',
                    (s.principal,s.environment,a.operation_id,kind,'TK-wrong-0001' if bad else None))
    if kind!='admit_bundle' or bad:
        with pytest.raises(Unavailable):observe(pg)
    else:assert observe(pg).records==()


def test_grant_definition_tamper_not_accepted(pg):
    seed(pg)
    with pg[0].cursor() as cur:cur.execute("UPDATE guild.mc_action_grants SET definition=jsonb_set(definition,'{work_id}','\"other-card\"')")
    with pytest.raises(Unavailable):observe(pg)


def test_real_observer_view_schema_and_page_coverage(pg,tmp_path):
    from tests.partnership.synth import service,Flow
    from services.partnership_tasks.agent_work_view import AgentWorkView
    from types import SimpleNamespace
    from tests.partnership.test_outbox import _admit_with_card,_card
    from services.partnership_tasks.agent_work_sources import TaskAnchor
    svc=service(tmp_path/'tasks',environment='dev');submit=svc.submit
    svc.submit=lambda command,token:submit(dict(command,environment='dev'),token)
    flow=Flow(svc);tid=flow.promoted_task()
    r=SimpleNamespace(svc=svc,flow=flow,tid=tid,view=AgentWorkView(svc,installation=pg[1].installation,
        epoch=pg[1].epoch,principal=pg[1].principal,scope_guard=pg[2],observer=pg[3]))
    response,_=_admit_with_card(r.svc,r.tid,_card());assert response['outcome']=='accepted'
    r.flow.promoted_task('0002')
    r.view.installation=pg[1].installation;r.view.epoch=pg[1].epoch
    r.view.scope_guard=pg[2];r.view.observer=pg[3];r.view.clock=lambda:datetime.now(timezone.utc)
    scope,_=r.view._scope('tok-mc');docs,tasks,relevant,_,_=r.view._collect(scope,None)
    _,anchors=r.view._operations(docs,tasks,relevant)
    t=replace(pg[-2],task_id=r.tid)
    actual=(*pg[:4],t,anchors[0]);seed(actual);control(actual)
    first=r.view.read('tok-mc',limit=1)
    second=r.view.read('tok-mc',limit=1,cursor=first['tasks']['next_cursor'])
    for out in (first,second,r.view.read('tok-mc',task_id=r.tid)):
        assert out['sources']['attempts']['state']=='observed'
        assert out['sources']['attempts']['coverage']=='current_delegation_rows'
        assert out['sources']['controls']['records'][0]['desired']=='stopped'
        assert out['sources']['effects']['state']=='unknown' and not out['complete']
    assert first['sources']['attempts']['records']==second['sources']['attempts']['records']


def test_query_lock_timeout_is_bounded(pg):
    c=pg[0];c.autocommit=False
    try:
        with c.cursor() as cur:cur.execute('LOCK TABLE guild.mc_delegations IN ACCESS EXCLUSIVE MODE')
        with pytest.raises(psycopg2.errors.LockNotAvailable):observe(pg)
    finally:c.rollback();c.autocommit=True
