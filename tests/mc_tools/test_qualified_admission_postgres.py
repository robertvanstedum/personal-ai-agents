"""Synthetic locked qualification authority + real epoch/enrollment/approval/files.

No production qualifier exists here. The fixture DB table is deliberately test
only; trusted deployments must supply their actual canonical authority adapter.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4
import json
from contextlib import contextmanager
import threading
import time

import pytest
from psycopg2.extras import RealDictCursor
import test_coordinator_job_start_postgres as bridge_fixture
from core.minimoi_actions.binding_store import BindingStore, RegistryUnavailable
from core.minimoi_actions.context import ActionContext, ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.installation import AUTHORITY, EpochPin
from core.mc_tools.qualified_admission import AdmissionTarget, QualifiedAdmission, Qualification
from core.mc_tools import job_starts
from core.mc_tools.proposals import ToolProposals
from services.agent_coordinator.job_start_bridge import DUTY, SchedulingFence
from services.agent_coordinator.store import LeaseStore

pytestmark=pytest.mark.skipif(not bridge_fixture.DSN,reason='disposable PostgreSQL required')
ROOT=Path(__file__).resolve().parents[2]

@pytest.fixture
def f():
    cls=bridge_fixture.CoordinatorJobStart;cls.setUpClass();obj=cls('runTest');ready=False
    try:
        obj.setUp();ready=True
        for name in ('001_runtime_bindings','007_installation_authority','008_runtime_enrollment','010_scoped_controls'):
            obj.sql((ROOT/'core/minimoi_actions/sql'/f'{name}.sql').read_text())
        obj.sql((ROOT/'core/mc_tools/sql/023_qualified_job_admission.sql').read_text())
        obj.sql('''TRUNCATE guild.mc_installations,guild.mc_runtime_sessions,guild.mc_runtime_bindings CASCADE;
            CREATE TABLE IF NOT EXISTS public.synthetic_qualification
            (id integer PRIMARY KEY,target jsonb,subject jsonb,expires_at timestamptz,allowed boolean);
            TRUNCATE public.synthetic_qualification''')
        yield obj
    finally:
        try:
            if ready:
                try:obj.sql('TRUNCATE guild.mc_installations CASCADE')
                finally:obj.tearDown()
        finally:cls.tearDownClass()

def pending(f):
    note='request-'+str(uuid4());ledger=f.claim(note,conv=bridge_fixture.CID)
    f.bind(ledger,note,conv=bridge_fixture.CID);f.run=f.runs[ledger]
    f.sql("INSERT INTO guild.floor_messages(floor,request_id,author,author_kind,author_label,text,record_mode,created_at) VALUES (%s,%s,%s,'owner','Owner','Synthetic approved work','on_record',clock_timestamp())",('shop-floor/'+bridge_fixture.CID,note,bridge_fixture.OWNER))
    offer=f.call('minimoi_delegate_research',{'agent':'claude-code','title':'Synthetic work'},key=bridge_fixture.session_key(bridge_fixture.CID))
    assert offer['status']=='needs_confirmation'
    with f.connect() as c,c.cursor(cursor_factory=RealDictCursor) as q:
        q.execute('SELECT * FROM guild.mc_tool_proposals ORDER BY created_at DESC LIMIT 1');p=dict(q.fetchone())
    return p,offer['data']['code']

def resolve(conn,target,subject,context,mode):
    with conn.cursor() as q:
        q.execute('SELECT target,subject,expires_at,allowed FROM public.synthetic_qualification WHERE id=1 FOR UPDATE')
        row=q.fetchone()
    if row is None:return None
    return Qualification(AdmissionTarget(**row[0]),Subject(**row[1]),row[2],'synthetic-locked-proof',row[3])

def enrolled(f,p,*,pin=None,role='author'):
    pin=pin or EpochPin(f.cfg.installation,'dev',str(uuid4()))
    if not f.sql('SELECT 1 FROM guild.mc_installations WHERE installation=%s',(pin.installation,)):
        with f.connect() as c:AUTHORITY.initialize(c,pin);AUTHORITY.activate(c,pin)
    target=AdmissionTarget(bridge_fixture.OWNER,bridge_fixture.CID,'task-distinct-from-guild-job',
        'explicit-work-mapping',str(p['proposal_id']),str(p['operation_id']),job_starts.request(p).arguments_sha256,
        'assignment-1',p['policy_version'],role)
    subject=Subject(target.principal,target.assigned_task_id,role,'runtime-'+uuid4().hex,'boot-'+uuid4().hex,
        'mc' if role=='author' else 'verifier','session-'+uuid4().hex,'run-'+uuid4().hex,'dispatch-'+uuid4().hex,
        1,'qualification-1',target.assignment_ref,target.policy_version,'synthetic-family','independent-domain')
    context=ActionContext(target.principal,subject.actor_id,'dev',target.conversation,'qualified-confirm',
        subject.dispatch_id,1,datetime.now(timezone.utc)+timedelta(minutes=5),target.policy_version,
        'role-v1','recorded','zero-spend',work_id=target.context_work_id)
    bindings=BindingStore(f.conn_factory)
    registered=bindings.admit(context,subject.runtime_call('dev').identity,subject.session_key)
    bindings.bind(registered.context_reference,subject.runtime_call('dev'))
    with f.connect() as c:
        cred=EnrollmentStore().issue(c,pin,subject,expires_at=context.expires_at,observation_only=role=='verifier')
        with c.cursor() as q:
            q.execute('''INSERT INTO public.synthetic_qualification VALUES (1,%s::jsonb,%s::jsonb,%s,true)
                ON CONFLICT(id) DO UPDATE SET target=excluded.target,subject=excluded.subject,
                expires_at=excluded.expires_at,allowed=true''',
                (json.dumps(asdict(target)),json.dumps(asdict(subject)),context.expires_at))
    admission=QualifiedAdmission(pin=pin,target=target,token=cred.token,
        binding_reference=registered.context_reference,resolve=resolve)
    handler=ToolProposals(f.conn_factory,principal=f.cfg.principal,environment='dev',policy=f.policy,
        lookup_job=f.resolver.lookup,start_research=f.resolver.start,admission=admission)
    store=LeaseStore(f.conn_factory,installation=pin.installation,environment='dev',instance='qualified-worker',
        session=str(uuid4()),restore_epoch=pin.epoch,mutation_gate_dir=f.cfg.gate_dir,sql_timeout_ms=1000,lease_ms=5000)
    return admission,handler,store,subject,cred,bindings

def confirm(handler,code):return handler._confirm(bridge_fixture.CID,'qualified-confirm',code)
def fence(f,store,token,p):
    return SchedulingFence(store,token,f.cfg.principal,str(p['proposal_id']),str(p['operation_id']))

def test_actual_qualified_confirmation_and_fenced_job_no_inline_start(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p)
    assert confirm(h,code)['operation']['state']=='saved'
    assert f.job(str(p['operation_id'])) is None
    assert confirm(h,code)['operation']['state']=='prepared'
    assert len(f.sql('SELECT * FROM guild.mc_grant_epochs'))==1
    token=s.acquire(DUTY);f.bridge.schedule(s,token,1)
    result=h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    assert result['operation']['state']=='verified'
    assert f.job(str(p['operation_id']))['execution_hold']
    assert a.target.assigned_task_id != f.job(str(p['operation_id']))['id']

def test_missing_qualifier_and_wrong_context_mapping_refuse(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p)
    with pytest.raises(ActionContractError,match='resolver_required'):
        QualifiedAdmission(pin=a.pin,target=a.target,token='unused',binding_reference='unused',resolve=None)
    h.admission=QualifiedAdmission(pin=a.pin,target=replace(a.target,context_work_id='task-distinct-from-guild-job'),
        token=a._token,binding_reference=a._reference,resolve=resolve)
    with pytest.raises(ActionContractError,match='context_mismatch'):confirm(h,code)
    assert f.one('SELECT state FROM guild.mc_tool_proposals')==('pending',)
    assert not f.sql("SELECT 1 FROM guild.mc_action_grants WHERE definition->>'approved_operation_id'=%s",(str(p['operation_id']),))
    assert not f.sql('SELECT 1 FROM guild.mc_grant_epochs')

@pytest.mark.parametrize('change',['assignment','qualification','design','policy'])
def test_changed_current_authority_or_exact_design_denies(f,change):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p)
    if change=='assignment':
        f.sql("UPDATE public.synthetic_qualification SET target=jsonb_set(target,'{assignment_ref}','\"assignment-2\"')")
    elif change=='qualification':f.sql('UPDATE public.synthetic_qualification SET allowed=false')
    elif change=='policy':f.sql("UPDATE public.synthetic_qualification SET subject=jsonb_set(subject,'{policy_version}','\"policy-2\"')")
    else:f.sql("UPDATE guild.mc_tool_proposals SET payload=jsonb_set(payload,'{title}','\"changed exact request\"')")
    with pytest.raises(ActionContractError):confirm(h,code)
    assert not f.sql("SELECT 1 FROM guild.mc_action_grants WHERE definition->>'approved_operation_id'=%s",(str(p['operation_id']),))
    assert not f.sql('SELECT 1 FROM guild.mc_grant_epochs')

@pytest.mark.parametrize('change',['revoke','rotate'])
def test_waiting_approval_observes_committed_revoke_or_epoch(f,change):
    p,code=pending(f);a,h,s,_,cred,_=enrolled(f,p);entered=threading.Event()
    with ThreadPoolExecutor(1) as pool:
        with f.connect() as held:
            AUTHORITY.check(held,a.pin)
            def attempt():entered.set();return confirm(h,code)
            future=pool.submit(attempt);assert entered.wait(2)
            # Wait until actual DB waiter exists, rather than assuming thread scheduling.
            bridge_fixture.wait_for(lambda:bool(f.sql("SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' AND pid<>pg_backend_pid()")),2)
            if change=='revoke':EnrollmentStore().revoke(held,a.pin,cred.credential_id)
            else:AUTHORITY.rotate(held,a.pin,replace(a.pin,epoch=str(uuid4())))
        with pytest.raises(ActionContractError):future.result(3)
    assert f.one('SELECT state FROM guild.mc_tool_proposals')==('pending',)
    assert not f.sql("SELECT 1 FROM guild.mc_action_grants WHERE definition->>'approved_operation_id'=%s",(str(p['operation_id']),))
    assert not f.sql('SELECT 1 FROM guild.mc_grant_epochs')

def test_owner_stop_runtime_binding_prevents_prepared_recovery(f):
    p,code=pending(f);a,h,s,subject,_,bindings=enrolled(f,p);confirm(h,code)
    token=s.acquire(DUTY);f.bridge.schedule(s,token,1)
    assert bindings.end(subject.runtime_call('dev').identity,subject.session_key,subject.dispatch_id,1,cancelled=True)
    with pytest.raises(ActionContractError):h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    assert f.job(str(p['operation_id'])) is None

def test_unknown_requires_fresh_verifier_not_original_author(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p);confirm(h,code);token=s.acquire(DUTY)
    f.bridge.schedule(s,token,1);original=h.start_research
    def lost(proposal):original(proposal);raise OSError('lost acknowledgment')
    h.start_research=lost
    assert h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))['operation']['state']=='unknown'
    with pytest.raises(ActionContractError,match='qualified_mode_invalid'):
        h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    _,verifier,_,_,_,_=enrolled(f,p,pin=a.pin,role='verifier')
    verifier.start_research=lambda _:pytest.fail('readback must not send')
    assert verifier.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))['operation']['state']=='verified'

def test_borrowed_binding_never_commits_and_rejects_autocommit(f):
    p,_=pending(f);a,_,_,subject,_,bindings=enrolled(f,p)
    c=f.conn_factory()
    try:
        c.autocommit=True
        with pytest.raises(RegistryUnavailable):bindings.borrowed_context(c,a._reference,subject.runtime_call('dev'))
        c.autocommit=False
        with c.cursor() as q:q.execute('UPDATE public.synthetic_qualification SET allowed=false')
        bindings.borrowed_context(c,a._reference,subject.runtime_call('dev'));c.rollback()
        assert f.one('SELECT allowed FROM public.synthetic_qualification')==(True,)
    finally:c.close()

def test_prepared_job_cannot_execute_using_verifier_credential(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p);confirm(h,code)
    token=s.acquire(DUTY);f.bridge.schedule(s,token,1)
    _,verifier,_,_,_,_=enrolled(f,p,pin=a.pin,role='verifier')
    with pytest.raises(ActionContractError,match='qualified_mode_invalid'):
        verifier.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    assert f.job(str(p['operation_id'])) is None

def test_concurrent_approval_and_recovery_serialize_without_reverse_proposal_lock(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p);token=s.acquire(DUTY)
    held=threading.Event();release=threading.Event()
    def paused(conn,target,subject,context,mode):
        result=resolve(conn,target,subject,context,mode)
        if not held.is_set():
            held.set();assert release.wait(2)
        return result
    a._resolve=paused
    with ThreadPoolExecutor(2) as pool:
        approval=pool.submit(confirm,h,code);assert held.wait(2)
        def recover():
            refs=f.bridge.schedule(s,token,1)
            assert len(refs)==1
            return h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
        recovery=pool.submit(recover)
        try:
            bridge_fixture.wait_for(lambda:bool(f.sql("SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' AND pid<>pg_backend_pid()")),2)
        finally:release.set()
        assert approval.result(3)['operation']['state']=='saved'
        assert recovery.result(3)['operation']['state']=='verified'
    assert f.job(str(p['operation_id']))['execution_hold']

def test_revoke_after_dispatch_commit_prevents_actual_file_mutation(f):
    p,code=pending(f);a,h,s,_,cred,_=enrolled(f,p);confirm(h,code)
    token=s.acquire(DUTY);f.bridge.schedule(s,token,1);base=fence(f,s,token,p)
    class RevokeBoundary:
        first=True
        def check(self,conn):base.check(conn)
        @contextmanager
        def transaction(self,handler):
            with base.transaction(handler) as conn:yield conn
            if self.first:
                self.first=False
                with f.connect() as conn:EnrollmentStore().revoke(conn,a.pin,cred.credential_id)
    with pytest.raises(ActionContractError,match='enrollment_not_authenticated'):
        h.recover_job_start_once(str(p['proposal_id']),fence=RevokeBoundary())
    assert f.job(str(p['operation_id'])) is None
    assert f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(p['operation_id']),))==('dispatched',)
    _,verifier,_,_,_,_=enrolled(f,p,pin=a.pin,role='verifier')
    verifier.start_research=lambda _:pytest.fail('uncertainty must not retry')
    # The dispatched owner's receipt lease still holds. Verifier cannot steal it.
    assert verifier.recover_job_start_once(str(p['proposal_id']),fence=base)['operation']['state']=='dispatched'
    f.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(str(p['operation_id']),))
    assert verifier.recover_job_start_once(str(p['proposal_id']),fence=base)['operation']['state']=='unknown'

def test_credential_expiry_after_qualification_lock_wait_is_rechecked(f):
    p,code=pending(f);a,h,_,_,cred,_=enrolled(f,p)
    f.sql("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '.15 second' WHERE credential_id=%s",(cred.credential_id,))
    with ThreadPoolExecutor(1) as pool:
        with f.connect() as held,held.cursor() as q:
            q.execute('SELECT 1 FROM public.synthetic_qualification FOR UPDATE')
            future=pool.submit(confirm,h,code)
            bridge_fixture.wait_for(lambda:bool(f.sql("SELECT 1 FROM pg_stat_activity WHERE wait_event_type='Lock' AND pid<>pg_backend_pid()")),2)
            q.execute("SELECT pg_sleep(.18)")
        with pytest.raises(ActionContractError,match='enrollment_not_authenticated'):future.result(3)
    assert f.one('SELECT state FROM guild.mc_tool_proposals')==('pending',)

def test_durable_requirement_blocks_unqualified_default_bridge_and_retry(f):
    p,code=pending(f);a,h,s,_,cred,_=enrolled(f,p);confirm(h,code)
    with f.connect() as conn:EnrollmentStore().revoke(conn,a.pin,cred.credential_id)
    token=s.acquire(DUTY)
    assert f.bridge(s,token,1)==1 # held per-item without starving other references
    assert f.job(str(p['operation_id'])) is None
    ordinary=f.resolver.handler(f.conn_factory)
    with pytest.raises(ActionContractError,match='qualified_admission_required'):confirm(ordinary,code)
    # A historical uncertain effect still cannot bypass current verifier checks.
    f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(str(p['operation_id']),))
    result=ordinary.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    assert result['operation']['code']=='qualified_admission_required'
    assert f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(p['operation_id']),))==('dispatched',)

def test_held_qualified_start_does_not_starve_later_unqualified_historical_readback(f):
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p);confirm(h,code)
    _historical,op=f.approved()
    # Existing receipt authority records uncertain historical dispatch, not an
    # authorized retry. Absent real JobStore readback must move it to unknown.
    f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(op,))
    token=s.acquire(DUTY);assert f.bridge(s,token,2)==2
    assert f.job(str(p['operation_id'])) is None and f.job(op) is None
    assert f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(p['operation_id']),))==('prepared',)
    state,generation=f.one('SELECT state,generation FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))
    assert state=='unknown' and generation>0

def test_qualification_wait_at_file_creation_cannot_outlive_original_grant(f):
    from core.minimoi_actions.grants import _decode
    p,code=pending(f);a,h,s,_,_,_=enrolled(f,p);confirm(h,code)
    token=s.acquire(DUTY);f.bridge.schedule(s,token,1)
    with f.connect() as c,c.cursor() as q:
        q.execute("SELECT definition FROM guild.mc_action_grants WHERE definition->>'approved_operation_id'=%s",(str(p['operation_id']),))
        definition=_decode(q.fetchone()[0]);deadline=datetime.now(timezone.utc)+timedelta(seconds=.4)
        definition=replace(definition,expires_at=deadline,approval_expires_at=deadline)
        q.execute('UPDATE guild.mc_action_grants SET definition=%s::jsonb,definition_digest=%s,expires_at=%s WHERE grant_id=%s',
                  (definition.encoded,definition.digest,deadline,definition.grant_id))
    creating=threading.Event(); original=h.start_research
    def waiting(conn,target,subject,context,mode):
        evidence=resolve(conn,target,subject,context,mode)
        if creating.is_set():
            with conn.cursor() as q:q.execute('SELECT pg_sleep(.45)')
        return evidence
    a._resolve=waiting
    def create(proposal):creating.set();return original(proposal)
    h.start_research=create
    result=h.recover_job_start_once(str(p['proposal_id']),fence=fence(f,s,token,p))
    assert creating.is_set()
    assert f.job(str(p['operation_id'])) is None
    assert result['operation']['state']=='unknown'

def test_issuance_strategy_cannot_substitute_capability_with_same_argument_digest(f):
    from core.minimoi_actions.grants import GrantDefinition
    from core.mc_tools import effects
    p,_=pending(f);a,_,_,_,_,_=enrolled(f,p)
    deadline=datetime.now(timezone.utc)+timedelta(minutes=2)
    definition=GrantDefinition(str(uuid4()),a.target.principal,'dev',a.target.conversation,
        tuple(dict.fromkeys((p['owner_turn_id'],'qualified-confirm'))),('mc',),a.target.policy_version,
        'issue.create',1,(a.target.request_digest,),1,deadline,proposal_id=a.target.proposal_id,
        approved_operation_id=a.target.operation_id,approval_expires_at=deadline)
    with pytest.raises(ActionContractError,match='qualified_issuance_mismatch'),f.connect() as conn:
        a.issue(conn,effects.GRANTS,definition)
    assert not f.sql('SELECT 1 FROM guild.mc_grant_epochs')
