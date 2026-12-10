"""Directory-linked offline issuer and canonical qualified route; synthetic only."""
from dataclasses import asdict,replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import json
import pytest
from test_task_assignment_admission_postgres import f,rig,approval,job
from test_agent_directory_postgres import cleanup_directory_fixture
from core.minimoi_actions.agent_directory import AgentDirectory,Card,InstalledRoute
from core.minimoi_actions.directory_admission import DirectoryAdmission
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.context import ActionContext
from core.minimoi_actions.qualification import QualificationStore
from core.mc_tools.job_starts import request
from services.agent_coordinator.task_admission import CanonicalTaskAdmissions,QualifiedJobResolver
from services.agent_coordinator.installed_admission import Requirement,StoredQualifications,issue_observed_session
from services.agent_coordinator.job_start_bridge import JobStartBridge,DUTY


@pytest.mark.parametrize('mode',['execute','reconcile'])
def test_explicit_linked_offline_issuance_and_canonical_route(rig,mode):
    r=rig;root=Path(__file__).resolve().parents[2]
    for name in ('009_observed_qualification','011_agent_directory','012_parent_session_links'):
        r.f.sql((root/'core/minimoi_actions/sql'/f'{name}.sql').read_text())
    try:
        old=r.enroll(mode);suffix=uuid4().hex
        who=replace(old,runtime_id='directory-'+suffix,instance_id='boot-'+suffix,session_key='session-'+suffix,
            dispatch_id='dispatch-'+suffix,qualification_ref='qual-'+suffix)
        operation=request(r.p).operation;profile='synthetic-job-route';transport='synthetic-transport'
        directory=AgentDirectory((InstalledRoute(transport,profile,('task',),(operation,),(('task',operation),)),))
        until=datetime.now(timezone.utc)+timedelta(minutes=3)
        with r.f.connect() as c:
            directory.put_card(c,r.authority.pin,who.principal,who.actor_id,
                Card('Synthetic control seat','synthetic','managed_session',transport,profile,'fixture-host',
                     ('task',),(operation,),('personal',)),request_id=str(uuid4()),expected_version=0)
            parent=directory.enroll(c,r.authority.pin,who.principal,who.actor_id,1,session_id=str(uuid4()),
                runtime_id=who.runtime_id,instance_id=who.instance_id,session_key=who.session_key,
                host_reference='fixture-host',expires_at=until,observation_only=mode=='reconcile')
        context=ActionContext(who.principal,who.actor_id,'dev',r.mapping.target.conversation,'qualified-confirm',who.dispatch_id,1,
            until,who.policy_version,'role','recorded','zero',work_id=r.mapping.target.context_work_id)
        binding=BindingStore(r.f.conn_factory,directory=directory,pin=r.authority.pin,principal=who.principal,
            parent_session_id=parent.identity.enrollment_session_id,work_kind='task',observation_only=mode=='reconcile')
        ref=binding.admit(context,who.runtime_call('dev').identity,who.session_key).context_reference
        binding.bind(ref,who.runtime_call('dev'))
        route=DirectoryAdmission(who.principal,who.task_id,who.role,mode,parent.identity.enrollment_session_id,
            'task',operation,profile,transport,'fixture-host',ref,context.conversation_id,context.work_id)
        requirement=Requirement(r.mapping.target.proposal_id,mode,profile,'1'*64,'2'*64,'3'*64)
        with r.f.connect() as c:
            QualificationStore().record(c,r.authority.pin,who,profile=profile,runtime_digest=requirement.runtime_digest,
                observer='synthetic-independent-observer',evidence_ref='fixture-'+suffix,evidence=b'Synthetic local verification only',
                observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=until,observation_only=mode=='reconcile')
        authority=CanonicalTaskAdmissions(pin=r.authority.pin,principal=who.principal,journal=r.svc.journal,
            mappings=(r.mapping,),credentials=lambda m,mo,seat,reference:r.credentials.get((mo,seat,reference)),
            policy=r.authority.policy,qualified=StoredQualifications((requirement,)),directory=directory,
            directory_mappings={(r.mapping.target.proposal_id,mode):route})
        descriptor={k:v for k,v in asdict(who).items() if k not in ('principal','task_id','role','actor_id','assignment_ref','policy_version')}
        descriptor['binding_reference']=ref
        path=Path(r.f.cfg.guild_dir)/('directory-descriptor-'+suffix+'.json');path.write_text(json.dumps(descriptor));path.chmod(0o600)
        with authority.guard(),r.f.connect() as c:
            issued=issue_observed_session(c,authority,r.mapping.target.proposal_id,r.mapping.target.operation_id,
                mode,str(path),expires_at=until)
        r.credentials[(mode,who.actor_id,who.assignment_ref)]=(issued.token,ref)
        with authority.guard(),r.f.connect() as c:
            admission=authority.build(r.mapping.target.proposal_id,r.mapping.target.operation_id,mode=mode)
            assert admission.check(c,conversation=context.conversation_id,mode=mode)==context
        if mode=='execute':
            r.authority=authority;r.resolver=QualifiedJobResolver(r.f.resolver,authority)
            r.bridge=JobStartBridge(r.resolver,retry_seconds=.1)
            assert approval(r)['operation']['state']=='saved'
            token=r.store.acquire(DUTY);r.bridge(r.store,token,1)
            assert job(r)['execution_hold'] and job(r)['state']=='queued'
    finally:
        cleanup_directory_fixture(SimpleNamespace(guard=r.f.connect()))

@pytest.mark.parametrize('where',['own','ancestor','foreign','missing','cycle'])
def test_generic_admission_pending_barrier_or_broken_ancestry(rig,where):
    from copy import deepcopy
    from core.canonical_json import digest
    from services.partnership_tasks.journal import Plan,Write
    from core.mc_tools.qualified_admission import AdmissionRefused
    r=rig;task=r.svc.get('task',r.tid,'tok-principal');records=[]
    barrier=dict(operation_id='OB-qresume-'+'a'*40,prepare_receipt_digest='sha256:'+'b'*64)
    if where=='own':task['pending_question_resume']=barrier
    else:
        parent=deepcopy(task);parent['task_id']='TK-parent-fixture';parent['parent_ref']=None
        task['parent_ref']=parent['task_id']
        if where=='ancestor':parent['pending_question_resume']=barrier
        if where=='foreign':parent['environment']='prod'
        if where=='cycle':parent['parent_ref']=r.tid
        if where!='missing':records.append(('tasks/'+parent['task_id']+'.json',parent))
    records.append(('tasks/'+r.tid+'.json',task))
    assert r.svc.journal.run(str(uuid4()),digest(records),lambda:Plan(
        [Write(path,row) for path,row in records],None,'synthetic-barrier-records'))['outcome']=='accepted'
    with r.authority.guard(),pytest.raises(AdmissionRefused,match='question_resume_pending|question_ancestry_invalid'):
        r.authority.build(r.mapping.target.proposal_id,r.mapping.target.operation_id,mode='execute')
    if where=='own':
        with r.authority.guard(),r.f.connect() as conn:
            observer=r.authority.build(r.mapping.target.proposal_id,r.mapping.target.operation_id,mode='reconcile')
            assert observer.check(conn,conversation=r.mapping.target.conversation,mode='reconcile') is not None
