"""Installed coordinator authority using actual task schema and stored observations."""
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from uuid import uuid4

import pytest
from test_task_assignment_admission_postgres import f,rig,approval,handler,job
from core.minimoi_actions.context import ActionContext
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.enrollment import Subject,EnrollmentStore
from core.mc_tools.qualified_admission import AdmissionRefused
from services.agent_coordinator.job_start_bridge import DUTY,SchedulingFence
from tests.partnership.synth import ref


def enroll_current(r,mode):
    with r.authority.guard():
        seat,reference=r.authority._assignment(r.mapping,mode)
        who=Subject(r.f.cfg.principal,r.tid,'author' if mode=='execute' else 'verifier',
            'runtime-'+uuid4().hex,'boot-'+uuid4().hex,seat,'session-'+uuid4().hex,'run-'+uuid4().hex,
            'dispatch-'+uuid4().hex,1,next(iter(r.allowed)),reference,r.mapping.target.policy_version,
            'synthetic-family','synthetic-independent-domain')
        context=ActionContext(who.principal,seat,'dev',r.mapping.target.conversation,'qualified-confirm',who.dispatch_id,
            1,datetime.now(timezone.utc)+timedelta(minutes=5),who.policy_version,'role','recorded','zero',
            work_id=r.mapping.target.context_work_id)
        bindings=BindingStore(r.f.conn_factory)
        registered=bindings.admit(context,who.runtime_call('dev').identity,who.session_key)
        bindings.bind(registered.context_reference,who.runtime_call('dev'))
        with r.f.connect() as c:
            credential=EnrollmentStore().issue(c,r.authority.pin,who,expires_at=context.expires_at,observation_only=mode=='reconcile')
        r.credentials[(mode,seat,reference)]=(credential.token,registered.context_reference)


def child_route(r):
    parent=r.tid;task=r.svc.get('task',parent,'tok-principal');child='TK-syn-child'
    r.flow.change(parent,'task.delegate',dict(child_task_id=child,holder='worker-a',outcome='Synthetic child work',
        done_when='Review synthetic result',return_window=None,fence_generation=task['fence_generation']),token='tok-mc')
    r.flow.state(child,'working');task=r.svc.get('task',child,'tok-principal')
    r.parent_tid=parent;r.tid=child
    r.mapping=replace(r.mapping,target=replace(r.mapping.target,assigned_task_id=child),
        control_version=f"{task['revision']}:{task['fence_generation']}")
    r.authority.mappings={r.mapping.target.proposal_id:r.mapping}
    enroll_current(r,'execute');enroll_current(r,'reconcile')
    return r


def unavailable(r):
    parent=r.svc.get('task',r.parent_tid,'tok-principal')
    before=r.svc.get('task',r.tid,'tok-principal')
    r.flow.change(r.parent_tid,'task.lead_unavailable',dict(evidence_refs=[ref('harness','synthetic-missed-checkpoint')],
        fence_generation=parent['fence_generation']))
    after=r.svc.get('task',r.tid,'tok-principal')
    assert (before['revision'],before['fence_generation'],before['assignments'])==(after['revision'],after['fence_generation'],after['assignments'])
    assert after['state']=='working'


def test_parent_lead_unavailable_after_child_approval_holds_prepared(rig):
    r=child_route(rig);approval(r);unavailable(r)
    token=r.store.acquire(DUTY);r.bridge(r.store,token,1)
    assert job(r) is None
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('prepared',)


@pytest.mark.parametrize('dispatch_gap',[False,True])
def test_persistent_ancestor_stop_blocks_child_and_preserves_readback(rig,dispatch_gap):
    from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
    r=child_route(rig);approval(r)
    def stop():
        with r.authority.guard(),r.f.connect() as conn:
            ScopedControls().command(conn,r.authority.pin,r.f.cfg.principal,
                Command(str(uuid4()),Target('subtree',r.parent_tid),'stop',0,
                        'synthetic-owner','canonical-parent-revision'))
    token=r.store.acquire(DUTY)
    if not dispatch_gap:
        stop();r.bridge(r.store,token,1)
    else:
        r.bridge.schedule(r.store,token,1)
        base=SchedulingFence(r.store,token,r.f.cfg.principal,str(r.p['proposal_id']),str(r.p['operation_id']))
        class StopBoundary:
            first=True
            def check(self,conn):base.check(conn)
            @contextmanager
            def transaction(self,h):
                with base.transaction(h) as conn:yield conn
                if self.first:self.first=False;stop()
        with pytest.raises(AdmissionRefused,match='scoped_control_stopped'):
            handler(r).recover_job_start_once(str(r.p['proposal_id']),fence=StopBoundary())
        r.f.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(str(r.p['operation_id']),))
        r.f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
        r.bridge(r.store,token,1)
        assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('unknown',)
    assert job(r) is None


def test_parent_lead_unavailable_in_dispatch_file_gap_still_allows_verifier_readback(rig):
    r=child_route(rig);approval(r);token=r.store.acquire(DUTY);r.bridge.schedule(r.store,token,1)
    base=SchedulingFence(r.store,token,r.f.cfg.principal,str(r.p['proposal_id']),str(r.p['operation_id']))
    class ParentBoundary:
        first=True
        def check(self,conn):base.check(conn)
        @contextmanager
        def transaction(self,h):
            with base.transaction(h) as conn:yield conn
            if self.first:self.first=False;unavailable(r)
    with pytest.raises(AdmissionRefused,match='task_lead_blocked'):
        handler(r).recover_job_start_once(str(r.p['proposal_id']),fence=ParentBoundary())
    assert job(r) is None
    r.f.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(str(r.p['operation_id']),))
    r.f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
    assert r.bridge(r.store,token,1)==1
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('unknown',)

from dataclasses import asdict
import json
from pathlib import Path
from core.minimoi_actions.qualification import QualificationStore
from services.agent_coordinator.installed_admission import (Requirement,StoredQualifications,
    PrivateCredentials,CredentialFile,CurrentPolicy,issue_observed_session,private_json)
from services.agent_coordinator.qualified_start_main import load_runtime


def private(path,value):
    path=Path(path);path.write_text(json.dumps(value));path.chmod(0o600);return str(path)


@pytest.fixture
def installed(rig):
    r=rig
    with r.f.connect() as c:
        with c.cursor() as cur:
            cur.execute(Path('core/minimoi_actions/sql/009_observed_qualification.sql').read_text())
            cur.execute('DELETE FROM guild.mc_observed_qualifications')
    reqs=tuple(Requirement(str(r.p['proposal_id']),mode,'synthetic-isolation-'+mode,'1'*64,'2'*64,'3'*64)
               for mode in ('execute','reconcile'))
    r.authority.qualified=StoredQualifications(reqs)
    from core.mc_tools.binding import activate_policy
    with r.f.connect() as c:
        activate_policy(c,environment=r.f.cfg.environment,policy_version=r.mapping.target.policy_version)
    r.authority.policy=CurrentPolicy(r.f.cfg.policy_path,r.f.cfg.authority_path,r.f.cfg.environment)
    r.subjects={};files=[]
    for mode in ('execute','reconcile'):
        # Replace the fixture's shared observation ref with an exact immutable
        # Subject-specific ref. Reusing the prior ref across identities is denied.
        with r.authority.guard():
            seat,reference=r.authority._assignment(r.mapping,mode)
            token,binding=r.credentials[(mode,seat,reference)]
            with r.f.connect() as c:
                who=EnrollmentStore().authenticate(c,r.authority.pin,token,principal=r.f.cfg.principal,
                    task_id=r.tid,role='author' if mode=='execute' else 'verifier',assignment_ref=reference,
                    policy_version=r.mapping.target.policy_version,mode=mode)
                # fixture synthetic credential subject is retained, so observations
                # get separate references by replacing the fixture credential too.
                who=replace(who,qualification_ref='observation-'+uuid4().hex,session_key='session-'+uuid4().hex,
                    dispatch_id='dispatch-'+uuid4().hex,run_id='run-'+uuid4().hex)
            expiry=datetime.now(timezone.utc)+timedelta(minutes=4)
            ctx=ActionContext(who.principal,who.actor_id,'dev',r.mapping.target.conversation,'qualified-confirm',
                who.dispatch_id,1,expiry,who.policy_version,'role','recorded','zero',work_id=r.mapping.target.context_work_id)
            b=BindingStore(r.f.conn_factory);reg=b.admit(ctx,who.runtime_call('dev').identity,who.session_key)
            b.bind(reg.context_reference,who.runtime_call('dev'));binding=reg.context_reference
            descriptor={k:v for k,v in asdict(who).items() if k not in
                        ('principal','task_id','role','actor_id','assignment_ref','policy_version')}
            descriptor['binding_reference']=binding
            path=private(Path(r.f.cfg.guild_dir)/('descriptor-'+mode+'.json'),descriptor)
            req=r.authority.qualified.requirement(r.mapping,mode)
            with r.f.connect() as c:
                QualificationStore().record(c,r.authority.pin,who,profile=req.profile,runtime_digest=req.runtime_digest,
                    observer='independent-synthetic-observer',evidence_ref='synthetic-evidence-'+uuid4().hex,
                    evidence=b'Synthetic local isolation only; not real provider evidence',
                    observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=expiry,
                    observation_only=mode=='reconcile')
                issued=issue_observed_session(c,r.authority,str(r.p['proposal_id']),str(r.p['operation_id']),mode,path,expires_at=expiry)
            scope=dict(installation=r.authority.pin.installation,environment='dev',restore_epoch=r.authority.pin.epoch,
                proposal_id=str(r.p['proposal_id']),operation_id=str(r.p['operation_id']),mode=mode,
                actor_id=seat,assignment_ref=reference)
            file=private(Path(r.f.cfg.guild_dir)/('credential-'+mode+'.json'),
                         dict(scope=scope,token=issued.token,binding_reference=binding))
            files.append(CredentialFile(str(r.p['proposal_id']),mode,file));r.subjects[mode]=who
    r.authority.credentials=PrivateCredentials(r.authority.pin,tuple(files))
    return r


def test_stored_observation_issuer_and_real_held_job(installed):
    r=installed;approval(r);token=r.store.acquire(DUTY)
    assert r.bridge(r.store,token,1)==1
    assert job(r)['state']=='queued' and job(r)['execution_hold']


@pytest.mark.parametrize('change',['revoke','expiry','profile','digest','credential','policy','stop'])
def test_stored_observation_live_denial_after_approval(installed,change):
    r=installed;approval(r)
    if change=='revoke':
        with r.f.connect() as c:QualificationStore().revoke(c,r.authority.pin,r.subjects['execute'].qualification_ref)
    elif change=='expiry':
        r.f.sql("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()-interval '1 second'")
    elif change in ('profile','digest'):
        old=r.authority.qualified.requirements
        r.authority.qualified=StoredQualifications(tuple(replace(x,**({'profile':'different-profile'} if change=='profile' else {'config_sha256':'4'*64})) for x in old))
    elif change=='credential':
        r.f.sql("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second'")
    elif change=='policy':Path(r.f.cfg.authority_path).write_text('{}')
    else:r.flow.state(r.tid,'canceled')
    token=r.store.acquire(DUTY);r.bridge(r.store,token,1)
    assert job(r) is None


def test_disabled_runtime_never_opens_references(tmp_path):
    path=private(tmp_path/'disabled.json',{'enabled':False,'dsn_file':'/missing','task_root':'/missing'})
    assert load_runtime(path) is None


def test_private_credentials_reject_permissions_and_symlinks(tmp_path):
    path=Path(private(tmp_path/'private.json',{'synthetic':True}));path.chmod(0o644)
    with pytest.raises(AdmissionRefused):private_json(str(path))
    path.chmod(0o600);link=tmp_path/'link.json';link.symlink_to(path)
    with pytest.raises(AdmissionRefused):private_json(str(link))


def config_file(r,instance):
    import os
    dsn=private(Path(r.f.cfg.guild_dir)/'dsn.json',{'dsn':os.environ['MC_BINDING_TEST_DSN']})
    value=dict(enabled=True,old_inline_starts_drained=True,restore_epoch=r.authority.pin.epoch,
        resolver=asdict(r.f.cfg),instance=instance,dsn_file=dsn,task_root=str(r.svc.journal.root),
        mappings=[asdict(r.mapping)],requirements=[asdict(x) for x in r.authority.qualified.requirements],
        credential_files=[asdict(x) for x in r.authority.credentials.files])
    return private(Path(r.f.cfg.guild_dir)/(instance+'.json'),value)


def configured_tick(path,ready,go,result):
    try:
        runtime=load_runtime(path);ready.set()
        if not go.wait(5):raise RuntimeError('test start timeout')
        result.put(runtime.tick(__import__('threading').Event()))
    except Exception as exc:
        result.put({'error':type(exc).__name__})


def test_two_installed_coordinator_processes_one_held_job(installed):
    import multiprocessing
    r=installed;approval(r);ctx=multiprocessing.get_context('spawn');go=ctx.Event();result=ctx.Queue()
    ready=[ctx.Event(),ctx.Event()]
    processes=[ctx.Process(target=configured_tick,args=(config_file(r,'installed-'+str(i)),ready[i],go,result)) for i in range(2)]
    try:
        for p in processes:p.start()
        assert all(e.wait(5) for e in ready);go.set()
        results=[result.get(timeout=12) for _ in processes]
        for p in processes:p.join(3);assert p.exitcode==0
        assert all(x.get(DUTY) in ('ok','busy') for x in results),results
        assert job(r)['execution_hold']
        assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('verified',)
        assert len(list((Path(r.f.cfg.guild_dir)/'jobs'/r.mapping.target.conversation).glob('j-*.json')))==1
    finally:
        go.set()
        for p in processes:
            if p.is_alive():p.kill();p.join(3)
        result.close()


def test_offline_issuer_requires_live_observation_and_actual_binding(installed):
    r=installed
    with r.authority.guard(),r.f.connect() as c:
        QualificationStore().revoke(c,r.authority.pin,r.subjects['execute'].qualification_ref)
    with r.authority.guard(),r.f.connect() as c:
        with pytest.raises(ValueError,match='qualification_unavailable'):
            issue_observed_session(c,r.authority,str(r.p['proposal_id']),str(r.p['operation_id']),'execute',
                str(Path(r.f.cfg.guild_dir)/'descriptor-execute.json'),
                expires_at=datetime.now(timezone.utc)+timedelta(minutes=1))


def test_installed_restored_verifier_observation_readback(installed):
    from services.agent_coordinator.job_start_bridge import rotate_job_start_epoch
    from services.agent_coordinator.store import LeaseStore
    r=installed;approval(r);token=r.store.acquire(DUTY);r.bridge.schedule(r.store,token,1)
    h=handler(r);original=h.start_research
    def lost(p):original(p);raise OSError('synthetic lost response')
    h.start_research=lost
    fence=SchedulingFence(r.store,token,r.f.cfg.principal,str(r.p['proposal_id']),str(r.p['operation_id']))
    assert h.recover_job_start_once(str(r.p['proposal_id']),fence=fence)['operation']['state']=='unknown'
    original_id=job(r)['id'];r.store.release(token)
    successor=replace(r.authority.pin,epoch=str(uuid4()))
    with r.authority.guard():rotate_job_start_epoch(r.store,successor)
    r.authority.pin=successor;r.flow.state(r.tid,'canceled')
    who=r.enroll('reconcile');req=r.authority.qualified.requirement(r.mapping,'reconcile')
    with r.authority.guard(),r.f.connect() as c:
        QualificationStore().record(c,successor,who,profile=req.profile,runtime_digest=req.runtime_digest,
            observer='fresh-independent-observer',evidence_ref='fresh-restore-observation',evidence=b'Synthetic restore verification',
            observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=datetime.now(timezone.utc)+timedelta(minutes=2),
            observation_only=True)
    token_value,binding=r.credentials[('reconcile',who.actor_id,who.assignment_ref)]
    file=r.authority.credentials.files[1]
    data=private_json(file.path);data['scope'].update(restore_epoch=successor.epoch,assignment_ref=who.assignment_ref)
    data.update(token=token_value,binding_reference=binding);private(file.path,data)
    r.authority.credentials=replace(r.authority.credentials,pin=successor)
    store=LeaseStore(r.f.conn_factory,installation=successor.installation,environment='dev',instance='restored',
        session=str(uuid4()),restore_epoch=successor.epoch,mutation_gate_dir=r.f.cfg.gate_dir)
    token=store.acquire(DUTY)
    r.f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
    assert r.bridge(store,token,1)==1
    assert job(r)['id']==original_id
    assert r.f.one('SELECT active FROM guild.mc_installations')==(False,)
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(str(r.p['operation_id']),))==('verified',)


def test_qualification_deadline_survives_later_binding_wait(installed):
    import time
    from test_qualified_admission_postgres import confirm
    r=installed;h=handler(r);real=h.admission._bindings.borrowed_context;calls=0
    def delayed(conn,*args):
        nonlocal calls
        calls+=1
        if calls==2:time.sleep(.35)
        return real(conn,*args)
    h.admission._bindings.borrowed_context=delayed
    r.f.sql("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()+interval '250 milliseconds'")
    with pytest.raises(AdmissionRefused,match='qualification_expired'):
        confirm(h,r.code)
    assert job(r) is None
    assert r.f.one('SELECT state FROM guild.mc_tool_proposals WHERE proposal_id=%s',(str(r.p['proposal_id']),))==('pending',)


def test_absent_credential_directory_is_per_item_refusal(installed):
    r=installed;approval(r)
    files=r.authority.credentials.files
    r.authority.credentials=replace(r.authority.credentials,files=(replace(files[0],path=r.f.cfg.guild_dir+'/missing/credential.json'),files[1]))
    _,other=r.f.approved()
    r.f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(other,))
    token=r.store.acquire(DUTY)
    assert r.bridge(r.store,token,2)==2
    assert job(r) is None
    assert r.f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(other,))==('unknown',)


def activate_in_process(dsn,version,ready,go,done,pids):
    import psycopg2
    from core.mc_tools.binding import activate_policy
    c=psycopg2.connect(dsn,connect_timeout=2,options='-c lock_timeout=4000 -c statement_timeout=5000')
    try:
        pids.put(c.get_backend_pid());ready.set()
        assert go.wait(30)
        with c:activate_policy(c,environment='dev',policy_version=version)
        done.set()
    finally:c.close()


def test_policy_activation_process_waits_through_approval_commit(installed):
    import multiprocessing,os,time,threading
    from concurrent.futures import ThreadPoolExecutor
    r=installed;entered=threading.Event();release=threading.Event();original=r.authority.qualified
    class PausedObservation:
        def __call__(self,*args):return original(*args)
        def expiry(self,*args):return original.expiry(*args)
        def for_mapping(self,*args):
            value=original.for_mapping(*args);entered.set()
            assert release.wait(3)
            return value
    r.authority.qualified=PausedObservation()
    ctx=multiprocessing.get_context('spawn');ready=ctx.Event();go=ctx.Event();done=ctx.Event();pids=ctx.Queue()
    new='mc-policy:replacement:'+'9'*64
    process=ctx.Process(target=activate_in_process,args=(os.environ['MC_BINDING_TEST_DSN'],new,ready,go,done,pids))
    try:
        with ThreadPoolExecutor(1) as pool:
            # Spawn and imports take seconds on a loaded runner, so the process is up and connected before the
            # approval is paused: only its activation has to happen inside the pause.
            process.start();assert ready.wait(30);pid=pids.get(timeout=2)
            future=pool.submit(approval,r);assert entered.wait(10);go.set()
            deadline=time.monotonic()+2
            while time.monotonic()<deadline:
                if r.f.one('SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s',(pid,))==('Lock',):break
                time.sleep(.01)
            else:pytest.fail('activation did not wait on admission authority')
            assert not done.is_set()
            release.set();assert future.result(3)['operation']['state']=='saved'
        process.join(4);assert process.exitcode==0 and done.is_set()
        assert r.f.one("SELECT policy_version FROM guild.mc_tool_policy WHERE environment='dev'")==(new,)
        # Stale files cannot reauthorize after the activation commit.
        token=r.store.acquire(DUTY);r.bridge(r.store,token,1);assert job(r) is None
    finally:
        release.set()
        if process.pid and process.is_alive():process.kill();process.join(3)
        pids.close()


@pytest.mark.parametrize('active',['missing','replacement'])
def test_policy_activation_required_not_inferred_from_files(installed,active):
    from core.mc_tools.binding import activate_policy
    r=installed
    with r.f.connect() as c:
        if active=='missing':
            with c.cursor() as cur:cur.execute("DELETE FROM guild.mc_tool_policy WHERE environment='dev'")
        else:activate_policy(c,environment='dev',policy_version='mc-policy:replacement:'+'8'*64)
    with pytest.raises(AdmissionRefused,match='task_policy_changed'):approval(r)
    assert job(r) is None
