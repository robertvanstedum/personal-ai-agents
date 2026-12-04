"""Actual TaskService commands/journal + PG identity/approval/receipt + JobStore.

Only provider qualification and credentials are synthetic trusted injected
sources; task assignment/Stop/current revision use the production task schema.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from uuid import uuid4
import threading
import pickle

import pytest
from test_qualified_admission_postgres import f, pending, enrolled, confirm
from core.agent_publisher.enrolled import assignment
from core.minimoi_actions.context import ActionContext,ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore
from core.minimoi_actions.binding_store import BindingStore
from core.mc_tools.qualified_admission import AdmissionRefused
from services.agent_coordinator.task_admission import CanonicalTaskAdmissions,TaskJobMapping,QualifiedJobResolver
from services.agent_coordinator.job_start_bridge import JobStartBridge,DUTY,SchedulingFence
from tests.partnership.synth import Flow,service,cmd,NOW,ref


def fixed_clock():return NOW

class DevFlow(Flow):
    def ok(self,command,token):
        command=dict(command,environment='dev')
        return super().ok(command,token)
    def change(self,tid,kind,payload,token="tok-principal"):
        task=self.svc.get('task',tid,'tok-principal')
        return self.ok(cmd(kind,'task',tid,payload,expected=task['revision'],environment='dev'),token)
    def state(self,tid,to):
        task=self.svc.get('task',tid,'tok-principal')
        return self.change(tid,'task.transition',dict(to=to,reason='Synthetic owner control',waiting=None,
            evidence_refs=[ref('harness','synthetic-task-control')],fence_generation=task['fence_generation']),token='tok-mc' if to=='working' else 'tok-principal')


@pytest.fixture
def rig(f):
    p,code=pending(f);old,h,store,subject,_,_=enrolled(f,p)
    svc=service(f.cfg.guild_dir+'/canonical-tasks',clock=fixed_clock,environment='dev');flow=DevFlow(svc)
    tid=flow.promoted_task();flow.state(tid,'working')
    task=svc.get('task',tid,'tok-principal')
    target=replace(old.target,assigned_task_id=tid)
    mapping=TaskJobMapping(target,f"{task['revision']}:{task['fence_generation']}",'personal')
    credentials={};allowed={subject.qualification_ref}
    authority=CanonicalTaskAdmissions(pin=old.pin,principal=f.cfg.principal,journal=svc.journal,mappings=(mapping,),
        credentials=lambda m,mode,seat,ref:credentials.get((mode,seat,ref)),
        policy=lambda conn,m,mode:h._policy_now(),
        qualified=lambda conn,pin,who,mode:who.qualification_ref in allowed)
    def enroll(mode='execute',actor=None):
        with authority.guard():
            current=authority.mappings.get(target.proposal_id,mapping)
            seat,ref=authority._assignment(current,mode)
            role='author' if mode=='execute' else 'verifier'
            who=replace(subject,task_id=tid,actor_id=actor or seat,role=role,assignment_ref=ref,
                runtime_id='runtime-'+uuid4().hex,instance_id='boot-'+uuid4().hex,session_key='session-'+uuid4().hex,
                dispatch_id='dispatch-'+uuid4().hex,run_id='run-'+uuid4().hex)
            context=ActionContext(target.principal,who.actor_id,'dev',target.conversation,'qualified-confirm',who.dispatch_id,1,
                datetime.now(timezone.utc)+timedelta(minutes=5),target.policy_version,'role','recorded','zero',
                work_id=target.context_work_id)
            bindings=BindingStore(f.conn_factory);registered=bindings.admit(context,who.runtime_call('dev').identity,who.session_key)
            bindings.bind(registered.context_reference,who.runtime_call('dev'))
            with f.connect() as c:
                issued=EnrollmentStore().issue(c,authority.pin,who,expires_at=context.expires_at,observation_only=mode=='reconcile')
            credentials[(mode,seat,ref)]=(issued.token,registered.context_reference)
            return who
    enroll();enroll('reconcile')
    resolver=QualifiedJobResolver(f.resolver,authority);bridge=JobStartBridge(resolver,retry_seconds=.1)
    return SimpleNamespace(f=f,p=p,code=code,svc=svc,flow=flow,tid=tid,task=task,authority=authority,
        mapping=mapping,resolver=resolver,bridge=bridge,store=store,enroll=enroll,credentials=credentials,allowed=allowed)


def handler(r):return r.resolver.handler_for(r.f.conn_factory,str(r.p['proposal_id']),str(r.p['operation_id']))
def job(r):return r.f.job(str(r.p['operation_id']))
def approval(r):return confirm(handler(r),r.code)

def test_real_task_lead_assignment_exact_reference_and_complete_job_recovery(rig):
    r=rig
    with r.authority.guard():
        seat,reference=r.authority._assignment(r.mapping,'execute')
        assert (seat,reference)==assignment(r.svc.journal,SimpleNamespace(task_id=r.tid,environment='dev',
            control_version=r.mapping.control_version),'publisher','personal',executing=True)
    assert approval(r)['operation']['state']=='saved'
    token=r.store.acquire(DUTY);assert r.bridge(r.store,token,1)==1
    assert job(r)['execution_hold'] and job(r)['state']=='queued'

@pytest.mark.parametrize('change',['stop','reassign'])
def test_current_task_change_after_approval_prevents_enqueue(rig,change):
    r=rig;approval(r)
    if change=='stop':r.flow.state(r.tid,'canceled')
    else:r.flow.change(r.tid,'task.assign',dict(role='lead',seat='cos',reason='Synthetic handoff'))
    token=r.store.acquire(DUTY);assert r.bridge(r.store,token,1)==1
    assert job(r) is None
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('prepared',)


@pytest.mark.parametrize('scope',['task','subtree','lead','holder','requested-agent','installation'])
@pytest.mark.parametrize('after_approval',[False,True])
def test_persistent_control_prevents_new_job_without_task_revision_change(rig,scope,after_approval):
    from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
    r=rig
    task=r.svc.get('task',r.tid,'tok-principal')
    if after_approval:approval(r)
    kind=scope if scope in ('task','subtree','installation') else 'seat'
    target={'task':r.tid,'subtree':r.tid,'lead':task['lead'],'holder':task['holder'],
            'requested-agent':r.p['payload']['agent'],'installation':r.authority.pin.installation}[scope]
    with r.authority.guard(),r.f.connect() as conn:
        ScopedControls().command(conn,r.authority.pin,r.f.cfg.principal,
            Command(str(uuid4()),Target(kind,target),'stop',0,'synthetic-owner',str(task['revision'])))
    if after_approval:
        token=r.store.acquire(DUTY);r.bridge(r.store,token,1)
    else:
        with pytest.raises(AdmissionRefused,match='scoped_control_stopped'):approval(r)
    assert job(r) is None
    assert r.svc.get('task',r.tid,'tok-principal')['revision']==task['revision']

def test_missing_trusted_mapping_is_held_not_inferred_from_job_or_worker(rig):
    r=rig;approval(r);r.authority.mappings={}
    token=r.store.acquire(DUTY);assert r.bridge(r.store,token,1)==1
    assert job(r) is None


def test_outer_guard_blocks_before_any_approval_connection_and_observes_stop(rig):
    r=rig;h=handler(r);attempt=threading.Event();opened=threading.Event()
    original=h._connect
    def connect():opened.set();return original()
    h._connect=connect
    with ThreadPoolExecutor(1) as pool:
        # Other Journal object models another TaskService writer on same store.
        other=service(r.svc.journal.root,clock=fixed_clock,environment='dev')
        with other.journal._locked():
            future=pool.submit(lambda:(attempt.set(),confirm(h,r.code))[1]);assert attempt.wait(1)
            with pytest.raises(AdmissionRefused,match='task_lock_busy'):future.result(2)
            assert not opened.is_set()
        r.flow.state(r.tid,'canceled')
        with pytest.raises(AdmissionRefused):confirm(h,r.code)
    assert r.f.one('SELECT state FROM guild.mc_tool_proposals WHERE proposal_id=%s',(str(r.p['proposal_id']),))==('pending',)


def test_stop_writer_waits_for_approval_commit_then_recovery_revalidates(rig):
    r=rig;entered=threading.Event();release=threading.Event();first=True
    original=r.authority.qualified
    def pause(conn,pin,subject,mode):
        nonlocal first
        if first:first=False;entered.set();assert release.wait(2)
        return original(conn,pin,subject,mode)
    r.authority.qualified=pause
    with ThreadPoolExecutor(2) as pool:
        h=handler(r);approve=pool.submit(confirm,h,r.code);assert entered.wait(2)
        other=service(r.svc.journal.root,clock=fixed_clock,environment='dev');otherflow=DevFlow(other)
        trying=threading.Event()
        def stop():trying.set();return otherflow.state(r.tid,'canceled')
        stopping=pool.submit(stop);assert trying.wait(1)
        assert not stopping.done()
        release.set();assert approve.result(3)['operation']['state']=='saved'
        assert stopping.result(3)['outcome']=='accepted'
    token=r.store.acquire(DUTY);r.bridge(r.store,token,1);assert job(r) is None


def test_stop_between_dispatch_and_file_phase_blocks_actual_job_and_allows_readback(rig):
    r=rig;approval(r);token=r.store.acquire(DUTY);r.bridge.schedule(r.store,token,1)
    base=SchedulingFence(r.store,token,r.f.cfg.principal,str(r.p['proposal_id']),str(r.p['operation_id']))
    class StopBoundary:
        first=True
        def check(self,conn):base.check(conn)
        @contextmanager
        def transaction(self,h):
            with base.transaction(h) as conn:yield conn
            if self.first:self.first=False;r.flow.state(r.tid,'canceled')
    with pytest.raises(AdmissionRefused):handler(r).recover_job_start_once(str(r.p['proposal_id']),fence=StopBoundary())
    assert job(r) is None
    r.f.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(str(r.p['operation_id']),))
    r.f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
    assert r.bridge(r.store,token,1)==1
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('unknown',)
    assert job(r) is None


def test_mixed_stopped_task_does_not_starve_legacy_historical_readback(rig):
    r=rig;approval(r);r.flow.state(r.tid,'canceled')
    _,op=r.f.approved();r.f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(op,))
    token=r.store.acquire(DUTY);assert r.bridge(r.store,token,2)==2
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))==('unknown',)
    assert job(r) is None


def test_guard_rejects_late_callback_and_preserves_real_lock_after_pickle(rig):
    r=rig
    with pytest.raises(AdmissionRefused,match='task_guard_required'):r.authority._assignment(r.mapping,'execute')
    clone=pickle.loads(pickle.dumps(r.authority.guard))
    with r.authority.guard():
        with pytest.raises(AdmissionRefused,match='task_lock_busy'):
            with clone():pass
    with clone():assert clone.journal.read('tasks/'+r.tid+'.json')['state']=='working'

def test_changed_mapping_is_held_while_later_historical_readback_continues(rig):
    r=rig;approval(r)
    changed=replace(r.mapping,target=replace(r.mapping.target,context_work_id='different-work'))
    r.authority.mappings={str(r.p['proposal_id']):changed}
    _,op=r.f.approved();r.f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(op,))
    token=r.store.acquire(DUTY);assert r.bridge(r.store,token,2)==2
    assert job(r) is None
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))==('unknown',)

@pytest.mark.parametrize('wrong_actor',[False,True])
def test_job_control_uses_lead_mc_not_distinct_artifact_holder(rig,wrong_actor):
    r=rig;r.flow.change(r.tid,'task.assign',dict(role='holder',seat='claude-code',reason='Synthetic worker assignment'))
    task=r.svc.get('task',r.tid,'tok-principal')
    r.mapping=replace(r.mapping,control_version=f"{task['revision']}:{task['fence_generation']}")
    r.authority.mappings={str(r.p['proposal_id']):r.mapping}
    if wrong_actor:
        r.enroll(actor='claude-code')
        with pytest.raises(AdmissionRefused,match='task_assignment_changed'):approval(r)
    else:
        assert approval(r)['operation']['state']=='saved'
        token=r.store.acquire(DUTY);r.bridge(r.store,token,1);assert job(r)['execution_hold']

@pytest.mark.parametrize('kind',['fifo-task','fifo-journal','directory-task'])
def test_nonregular_canonical_inputs_refused_before_refresh(rig,kind,monkeypatch):
    import os
    r=rig;root=r.svc.journal.root
    if kind=='fifo-journal':
        path=root/'journal/journal.jsonl';saved=path.with_suffix('.saved');path.rename(saved)
    else:path=root/'tasks/TK-blocking.json';saved=None
    if kind=='directory-task':path.mkdir()
    else:os.mkfifo(path)
    monkeypatch.setattr(r.svc.journal,'_refresh',lambda:pytest.fail('nonregular input must never be opened'))
    try:
        with pytest.raises(AdmissionRefused,match='task_store_bounds'):
            with r.authority.guard():pass
    finally:
        if path.is_dir():path.rmdir()
        else:path.unlink()
        if saved:saved.rename(path)

def test_new_epoch_quarantine_uses_current_task_verifier_for_original_job_readback(rig):
    from services.agent_coordinator.job_start_bridge import rotate_job_start_epoch
    from services.agent_coordinator.store import LeaseStore
    r=rig;approval(r);token=r.store.acquire(DUTY);r.bridge.schedule(r.store,token,1)
    h=handler(r);original=h.start_research
    def lost(p):original(p);raise OSError('synthetic lost response')
    h.start_research=lost
    old_fence=SchedulingFence(r.store,token,r.f.cfg.principal,str(r.p['proposal_id']),str(r.p['operation_id']))
    assert h.recover_job_start_once(str(r.p['proposal_id']),fence=old_fence)['operation']['state']=='unknown'
    original_job=job(r)['id'];r.store.release(token)
    successor=replace(r.authority.pin,epoch=str(uuid4()))
    with r.authority.guard():rotate_job_start_epoch(r.store,successor)
    r.authority.pin=successor # trusted operator restart pin, never DB auto-adoption
    r.flow.state(r.tid,'canceled');r.enroll('reconcile')
    replacement=LeaseStore(r.f.conn_factory,installation=successor.installation,environment='dev',instance='restored',
        session=str(uuid4()),restore_epoch=successor.epoch,mutation_gate_dir=r.f.cfg.gate_dir)
    new_token=replacement.acquire(DUTY)
    r.f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
    assert r.bridge(replacement,new_token,1)==1
    assert job(r)['id']==original_job
    assert r.f.one('SELECT active FROM guild.mc_installations')==(False,)
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('verified',)
