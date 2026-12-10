"""Real Journal + installed policy + qualification/enrollment PG composition."""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import hashlib,json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import psycopg2
import pytest
from tests.agent_publisher_runtime.test_installation import installation,write
from tests.partnership.test_agent_work_publication import pubrig,pg,DSN
from services.agent_publisher_runtime.installation import PublisherInstallation,canonical
from services.agent_publisher_runtime.composition import compose_authority
from services.agent_publisher_runtime.broker import InstalledBroker
from core.agent_publisher.local_checks import LocalChecks
from core.workshop_journal.errors import SourceRefused
from core.agent_publisher.enrolled import assignment,ROLES
from core.minimoi_actions.enrollment import EnrollmentStore,Subject
from core.minimoi_actions.qualification import QualificationStore
from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
from services.partnership_tasks.auth import Binding,token_sha256
from services.partnership_tasks.publication_candidates import KIND
from tests.partnership import synth

pytestmark=pytest.mark.skipif(not DSN,reason='guarded disposable PG required')

@pytest.fixture
def installed(installation,monkeypatch):
    r,i,d,a=installation
    original=synth.cmd
    def command(*args,**kw):kw['environment']='dev';return original(*args,**kw)
    monkeypatch.setattr(synth,'cmd',command)
    svc=synth.service(Path(d['task_root']),environment='dev',clock=lambda:datetime.now(timezone.utc).isoformat())
    flow=synth.Flow(svc);tid=flow.promoted_task()
    flow.transition(tid,'working',evidence=[synth.ref('harness','synthetic-start')])
    for role,seat in [('holder','worker-a'),('verifier','codex')]:
        task=svc.get('task',tid,'tok-principal')
        flow.ok(synth.cmd('task.assign','task',tid,dict(role=role,seat=seat,reason='synthetic'),expected=task['revision']),'tok-principal')
    artifact=canonical({'files':{'result.txt':'synthetic verified bytes'},'message':'synthetic result'})
    artifact_sha=r.kept.put(artifact)
    task=svc.get('task',tid,'tok-principal')
    flow.ok(synth.cmd('task.submit_artifacts','task',tid,dict(artifacts=[synth.ref('artifacts','synthetic-result','sha256:'+artifact_sha,edition='1')],fence_generation=task['fence_generation']),expected=task['revision']),'tok-worker')
    task=svc.get('task',tid,'tok-principal');d['task_id']=tid
    draft_root=Path(d['disposable_root'])/'draft';draft_root.mkdir(mode=0o700)
    d['targets']['draft']=dict(kind='local_draft',version='absent',object_root=str(draft_root),prerequisite_target_id='local-approved')
    write(Path(i.path),d);a['config_sha256']=hashlib.sha256(canonical(d)).hexdigest();write(Path(i.approval_path),a)
    i=PublisherInstallation.load(i.path,i.approval_path)
    pub=replace(r.pub,artifact_sha256=artifact_sha,task_id=tid,control_version=f"{task['revision']}:{task['fence_generation']}",operation_id=str(uuid4()),quality_ref=str(uuid4()))
    connect=lambda:psycopg2.connect(DSN)
    authority,repository=compose_authority(i,svc,connect);tokens={};ids={}
    with connect() as conn:
        for role in ('publisher','author','test','review','verifier'):
            seat,ref=assignment(svc.journal,pub,role,'personal',executing=True)
            subject=Subject('principal',tid,ROLES[role][0],'runtime-'+role,'boot-'+role,seat,'session-'+role,'run-'+role,'dispatch-'+role,1,'qualification-'+str(uuid4()),ref,i.version,'family-'+role,'domain-'+role)
            now=datetime.now(timezone.utc)
            QualificationStore().record(conn,i.pin,subject,profile='profile',runtime_digest='e'*64,observer='independent-observer',evidence_ref='synthetic-evidence',evidence=b'synthetic qualification fixture only',observed_at=now,expires_at=now+timedelta(minutes=10),observation_only=role=='verifier')
            issued=EnrollmentStore().issue(conn,i.pin,subject,expires_at=now+timedelta(minutes=10));tokens[role]=issued.token;ids[role]=issued.credential_id
    for role in ('publisher','verifier'):
        p=Path(d['identity_root'])/d['credentials'][role];p.write_text(tokens[role]);p.chmod(0o600)
    broker_token='synthetic-broker'
    svc.bindings._by_hash[token_sha256(broker_token)]=Binding('bind-runtime-broker','mc','principal','dev','platform',frozenset({'personal'}),frozenset({'personal'}),frozenset({KIND}),None,None)
    import subprocess
    from services.agent_publisher_runtime.runtime import build
    subprocess.run(['/usr/bin/git','init','--bare',d['targets']['local-approved']['path']],check=True,capture_output=True,
                   env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null'})
    path=Path(d['identity_root'])/d['credentials']['broker'];path.write_text(broker_token);path.chmod(0o600)
    runtime=build(i.path,i.approval_path,service=svc,connect=connect)
    broker=runtime.broker
    git=runtime._publishers[pub.target].target;bare,_=git.targets[pub.target]
    tree=git._git(bare,'mktree',data=b'').strip().decode()
    base=git._git(bare,'commit-tree',tree,data=b'synthetic base').strip().decode()
    pub=replace(pub,base_revision=base,result_revision=git.prepare_commit(pub.target,artifact,base))
    broker.submit(tokens['author'],pub,artifact)
    for role in ('test','review'):broker.deliver(tokens[role],role,pub)
    return SimpleNamespace(runtime=runtime,broker=broker,svc=svc,pub=pub,tokens=tokens,ids=ids,connect=connect,installation=i,kept=r.kept,authority=authority)


def candidate(r):return r.broker.candidate(r.pub,author_token=r.tokens['author'],test_token=r.tokens['test'],review_tokens=(r.tokens['review'],))


def stop(r,target):
    with r.connect() as conn:
        ScopedControls().command(conn,r.installation.pin,'principal',Command(str(uuid4()),target,'stop',0,'owner','1'))


def test_actual_installed_pipeline_and_duplicate_receipt(installed):
    r=installed;s=candidate(r);again=candidate(r)
    assert s._receipt==again._receipt
    assert s.tests()[0].status=='passed'
    s.review(verdict='approved',blocking_findings=(),report=b'independent synthetic review')
    assert s.seal().author.session==r.ids['author']
    rows=[e for e in r.svc.journal.entries() if e.get('t')=='completed' and e.get('kind')==KIND]
    assert len(rows)==1
    raw=json.dumps(rows)
    assert all(token not in raw for token in r.tokens.values())


@pytest.mark.parametrize('target',[Target('installation','fixture'),Target('task','TASK'),Target('seat','codex')])
@pytest.mark.parametrize('action',['tests','review','seal'])
def test_stop_after_candidate_prevents_evidence(installed,target,action,monkeypatch):
    r=installed;s=candidate(r)
    if target.id=='TASK':target=Target('task',r.pub.task_id)
    stop(r,target)
    def forbidden(*a,**kw):pytest.fail('evidence action invoked after Stop')
    monkeypatch.setattr(r.broker._broker,action,forbidden)
    with pytest.raises(ValueError):
        if action=='review':s.review(verdict='approved',blocking_findings=(),report=b'x')
        else:getattr(s,action)()


def test_stop_during_receipt_replay_is_rechecked(installed,monkeypatch):
    r=installed;s=candidate(r);original=r.broker._writer.record
    def replay(*a,**kw):
        result=original(*a,**kw);stop(r,Target('task',r.pub.task_id));return result
    monkeypatch.setattr(r.broker._writer,'record',replay)
    monkeypatch.setattr(r.broker._broker,'tests',lambda *a:pytest.fail('ran after replay Stop'))
    with pytest.raises(ValueError):s.tests()


def test_revoked_author_receipt_does_not_enable_tests(installed):
    r=installed;s=candidate(r)
    with r.connect() as conn:EnrollmentStore().revoke(conn,r.installation.pin,r.ids['author'])
    with pytest.raises(ValueError):s.tests()


def test_failed_checks_cannot_seal(installed):
    r=installed;s=candidate(r)
    r.broker._broker.test_runner=LocalChecks({'unit':('/usr/bin/false',)},timeout=2)
    assert s.tests()[0].status=='failed'
    s.review(verdict='approved',blocking_findings=(),report=b'independent report')
    with pytest.raises(ValueError):s.seal()


def test_lost_candidate_response_retry_uses_one_receipt(installed,monkeypatch):
    r=installed;original=r.broker._writer.record
    def lost(*a,**kw):
        original(*a,**kw);raise ConnectionError('synthetic lost result')
    monkeypatch.setattr(r.broker._writer,'record',lost)
    with pytest.raises(ConnectionError):candidate(r)
    with pytest.raises(SourceRefused):r.kept.resolve(r.pub.scope[:2],'tests',r.pub.quality_ref)
    monkeypatch.setattr(r.broker._writer,'record',original)
    s=candidate(r);assert s._receipt
    rows=[e for e in r.svc.journal.entries() if e.get('t')=='completed' and e.get('kind')==KIND]
    assert len(rows)==1


def test_missing_tests_and_blocking_review_cannot_seal(installed):
    r=installed;s=candidate(r)
    with pytest.raises(SourceRefused):s.seal()
    s.tests();s.review(verdict='rejected',blocking_findings=('blocking synthetic finding',),report=b'negative independent evidence')
    with pytest.raises(ValueError):s.seal()
    with pytest.raises(SourceRefused):r.kept.resolve(r.pub.scope[:2],'quality',r.pub.quality_ref)


def test_runtime_publish_requires_own_candidate_and_retained_approval(installed):
    r=installed
    with pytest.raises(ValueError):r.runtime.publish(object())
    s=candidate(r)
    # Existing publisher cannot invent an owner-approved retained operation.
    with pytest.raises(SourceRefused):r.runtime.publish(s)


def test_review_entry_points_need_the_installed_runner_and_a_current_candidate(installed):
    r=installed;s=candidate(r);calls=[]
    for call in (lambda x:r.runtime.request_review(x,'TK-review','lead-client'),lambda x:r.runtime.record_review(x,'TK-review')):
        r.runtime._reviews=None
        with pytest.raises(ValueError,match='review_runner_unavailable'):call(s)
        r.runtime._reviews=SimpleNamespace(request=lambda *a:calls.append(a) or 'asked',record=lambda *a:calls.append(a) or 'recorded')
        with pytest.raises(ValueError,match='installed_candidate_required'):call(object())
        assert call(s) in ('asked','recorded')
    assert calls==[(r.pub,'TK-review','lead-client'),(s,r.pub,'TK-review')]
    stop(r,Target('task',r.pub.task_id))
    with pytest.raises(ValueError):r.runtime.request_review(s,'TK-review','lead-client')
    with pytest.raises(ValueError):r.runtime.record_review(s,'TK-review')
    assert len(calls)==2


def test_installed_reviewer_seat_is_the_only_source_of_a_verdict(installed,monkeypatch):
    r=installed;s=candidate(r);config=dict(r.broker._installation.config,review_runner={})
    monkeypatch.setattr(PublisherInstallation,'config',property(lambda self:config))
    monkeypatch.setattr(PublisherInstallation,'unchanged',lambda self:self) # changed configuration is refused elsewhere
    with pytest.raises(ValueError,match='review_launch_required'):s.review(verdict='approved',blocking_findings=(),report=b'typed in')
    s.tests();s._review_launched(verdict='approved',blocking_findings=(),report=b'from the launch');assert s.seal()


def test_timed_out_check_prohibits_seal(installed):
    r=installed;s=candidate(r)
    r.broker._broker.test_runner=LocalChecks({'unit':('/bin/sleep','1')},timeout=.02)
    assert s.tests()[0].status=='timed_out'
    s.review(verdict='approved',blocking_findings=(),report=b'independent report')
    with pytest.raises(ValueError):s.seal()


@pytest.mark.parametrize('kind',['credential','qualification'])
def test_earlier_authority_expiry_during_later_lookup_denies(installed,monkeypatch,kind):
    r=installed;s=candidate(r);a=r.broker._authority;original=a.token_snapshot
    def later(conn,pub,token,role,policy,mode):
        who=original(conn,pub,token,role,policy,mode)
        if role=='review':
            with conn.cursor() as cur:
                if kind=='credential':
                    cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(r.ids['author'],))
                else:
                    cur.execute("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()-interval '1 microsecond' WHERE qualification_ref=(SELECT subject->>'qualification_ref' FROM guild.mc_runtime_enrollments WHERE credential_id=%s)",(r.ids['author'],))
        return who
    monkeypatch.setattr(a,'token_snapshot',later)
    monkeypatch.setattr(r.broker._broker,'tests',lambda *a:pytest.fail('executed expired selection'))
    with pytest.raises(ValueError,match='expired'):s.tests()


def approved(r):
    from core.minimoi_actions.grants import GrantDefinition
    from core.minimoi_actions.context import ActionContext
    from core.minimoi_actions.receipts import EffectIntent
    from core.minimoi_actions.installation import InstallationAuthority
    s=candidate(r);s.tests();s.review(verdict='approved',blocking_findings=(),report=b'independent synthetic review');s.seal()
    pub=r.pub;gid=str(uuid4());proposal=str(uuid4());expiry=datetime.now(timezone.utc)+timedelta(minutes=5)
    context=ActionContext(pub.principal_id,'mc','dev','conversation','owner-turn','dispatch',1,expiry,r.installation.version,'role','private','zero-spend',(gid,),pub.task_id)
    intent=EffectIntent(pub.operation_id,pub.request,grant_id=gid,proposal_id=proposal,expected_target_version=pub.target_version)
    grant=GrantDefinition(gid,pub.principal_id,'dev','conversation',('owner-turn',),('mc',),r.installation.version,'artifact.publish',1,(pub.request.arguments_sha256,),1,expiry,work_id=pub.task_id,proposal_id=proposal,approved_operation_id=pub.operation_id,approval_expires_at=expiry,expected_target_version=pub.target_version)
    # Explicit synthetic privileged fixture issuance, never runtime self-approval.
    with r.connect() as conn:InstallationAuthority().issue_grant(conn,r.installation.pin,r.runtime._repository.grants,grant)
    r.runtime.retain_approved_operation(s,context,intent)
    return s


def test_actual_runtime_grant_git_dispatch_duplicate_and_readback(installed,monkeypatch):
    r=installed;s=approved(r);target=r.runtime._publishers[r.pub.target].target;original=target.send;calls=[]
    def lost(*a):calls.append(1);original(*a);raise OSError('synthetic lost target response')
    monkeypatch.setattr(target,'send',lost)
    row=r.runtime.publish(s)
    assert row['state']=='verified' and r.runtime.publish(s)==row and len(calls)==1
    assert r.runtime.reconcile(r.pub.target,r.pub.operation_id)==row
    path,ref=target.targets[r.pub.target]
    assert target._git(path,'rev-parse',ref).strip().decode()==r.pub.result_revision


def test_dispatch_loss_reconcile_after_author_publisher_revoke(installed,monkeypatch):
    class Crash(BaseException):pass
    r=installed;s=approved(r);target=r.runtime._publishers[r.pub.target].target;original=target.send
    def crash(*a):original(*a);raise Crash()
    monkeypatch.setattr(target,'send',crash)
    with pytest.raises(Crash):r.runtime.publish(s)
    with r.connect() as conn:
        for role in ('author','publisher'):EnrollmentStore().revoke(conn,r.installation.pin,r.ids[role])
        # Synthetic passage beyond the abandoned lease; no live lease stealing.
        with conn.cursor() as cur:cur.execute("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(r.pub.operation_id,))
    assert r.runtime.reconcile(r.pub.target,r.pub.operation_id)['state']=='verified'
    with pytest.raises(ValueError):r.runtime.publish(s)


def test_concurrent_installed_publishes_share_one_effect(installed):
    from concurrent.futures import ThreadPoolExecutor
    r=installed;s=approved(r)
    with ThreadPoolExecutor(2) as pool:rows=list(pool.map(lambda _:r.runtime.publish(s),range(2)))
    assert len({row['receipt_id'] for row in rows})==1
    target=r.runtime._publishers[r.pub.target].target;path,_=target.targets[r.pub.target]
    assert len(target._git(path,'for-each-ref','--format=%(refname)','refs/minimoi-effects').splitlines())==1


def test_separate_passed_work_draft_runtime_requires_own_receipt(installed):
    r=installed;task=r.svc.get('task',r.pub.task_id,'tok-principal')
    git_pub=replace(r.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()),control_version=f"{task['revision']+1}:{task['fence_generation']}")
    draft_bytes=canonical(dict(git_operation_id=git_pub.operation_id,git_request_sha256=git_pub.request.arguments_sha256,title='Synthetic passed work',body='All independently verified checks passed',draft=True))
    sha=r.kept.put(draft_bytes)
    flow=synth.Flow(r.svc)
    flow.ok(synth.cmd('task.submit_artifacts','task',git_pub.task_id,dict(artifacts=[synth.ref('artifacts','git-result','sha256:'+git_pub.artifact_sha256,edition='1'),synth.ref('artifacts','draft-result','sha256:'+sha,edition='1')],fence_generation=task['fence_generation']),expected=task['revision']),'tok-worker')
    def prepare(pub):
        r.pub=pub;r.broker.submit(r.tokens['author'],pub,r.kept.get(pub.artifact_sha256))
        for role in ('test','review'):r.broker.deliver(r.tokens[role],role,pub)
        return approved(r)
    git_session=prepare(git_pub);git_receipt=r.runtime.publish(git_session)
    draft_pub=replace(git_pub,operation_id=str(uuid4()),quality_ref=str(uuid4()),artifact_sha256=sha,target='draft',draft=True)
    draft_session=prepare(draft_pub);draft_receipt=r.runtime.publish(draft_session)
    assert git_receipt['state']==draft_receipt['state']=='verified'
    assert git_receipt['receipt_id']!=draft_receipt['receipt_id']
    assert r.runtime.publish(draft_session)==draft_receipt
    assert r.runtime.reconcile('draft',draft_pub.operation_id)==draft_receipt
    with r.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts WHERE principal_id=%s AND environment=%s',(draft_pub.principal_id,draft_pub.environment))
        assert cur.fetchone()==(2,)
