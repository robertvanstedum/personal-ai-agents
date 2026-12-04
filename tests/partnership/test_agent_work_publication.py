from dataclasses import asdict,replace
from datetime import datetime,timedelta,timezone
import hashlib,json
from types import SimpleNamespace
from uuid import uuid4
import pytest
from tests.partnership.test_agent_work_pg import pg,DSN,BASE
from services.partnership_tasks.agent_work_assignments import assignments
from services.partnership_tasks.agent_work_publication import PublicationObserver,Candidate,ReadPolicy
from services.partnership_tasks.agent_work_retained import PassiveRetained
from services.partnership_tasks.agent_work_journal import Unavailable
from services.partnership_tasks.agent_work_sources import TaskAnchor
from core.agent_publisher.contracts import Publication,Identity,Check
from core.agent_publisher.retained import Retained,EvidenceBroker,encoded
from core.minimoi_actions.grants import GrantDefinition,GrantStore,CapabilityRule
from core.minimoi_actions.context import ActionContext
from core.minimoi_actions.receipts import EffectIntent

pytestmark=pytest.mark.skipif(not DSN,reason='requires guarded disposable PG fixture')

@pytest.fixture
def pubrig(pg,tmp_path):
    c,s,p,b,t,_=pg
    with c.cursor() as cur:
        for file in ['008_runtime_enrollment.sql','009_observed_qualification.sql']:
            cur.execute((BASE/'core/minimoi_actions/sql'/file).read_text())
    kept=Retained(tmp_path/'retained');artifact=kept.put(b'exact artifact')
    pub=Publication(str(uuid4()),s.principal,s.environment,s.installation,s.epoch,t.task_id,'1:0',artifact,'base','result','local-approved','v1',str(uuid4()),('unit',))
    task=dict(task_id=t.task_id,environment='dev',data_scope='personal',holder='author',lead='publisher',parent_ref=None,assignments=[
        dict(role=role,seat=seat,from_revision=1,to_revision=None,command_id='assignment',effective_from_at='2026-12-01T00:00:00Z',effective_to_at=None,reason=None)
        for role,seat in [('holder','author'),('verifier','reviewer'),('lead','publisher')]])
    anchor=replace(t,artifact_sets=(('sha256:'+'f'*64,('sha256:'+artifact,)),),assignments=assignments({},task))
    policy=ReadPolicy('policy',('unit',),True,True,tuple((role,'profile','e'*64) for role in ('author','test','review')),'push')
    r=SimpleNamespace(c=c,scope=s,pin=p,base=b,kept=kept,pub=pub,task=task,anchor=anchor,policy=policy,people={},subjects={},status='passed')
    def enroll(role,actor=None):
        cid=str(uuid4());actor=actor or ('author' if role=='author' else 'reviewer')
        assignment=next(a for a in anchor.assignments if a.role==role and a.scheme=='publisher-assignment/1')
        sub=dict(principal=s.principal,task_id=t.task_id,role={'test':'executor','review':'reviewer','author':'author'}[role],runtime_id='runtime-'+cid,
            instance_id='instance-'+cid,actor_id=actor,session_key='session-'+cid,run_id='run-'+cid,dispatch_id='dispatch-'+cid,generation=1,
            qualification_ref='qual-'+cid,assignment_ref=assignment.assignment_ref,policy_version='policy',family='family-'+role,failure_domain='domain-'+role)
        expires=datetime.now(timezone.utc)+timedelta(hours=1)
        with c.cursor() as cur:
            cur.execute('''INSERT INTO guild.mc_runtime_enrollments(credential_id,installation,environment,restore_epoch,principal,task_id,role,runtime_id,instance_id,session_key,token_sha256,subject,expires_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (cid,s.installation,s.environment,s.epoch,s.principal,t.task_id,sub['role'],sub['runtime_id'],sub['instance_id'],sub['session_key'],hashlib.sha256(cid.encode()).hexdigest(),json.dumps(sub),expires))
            cur.execute('''INSERT INTO guild.mc_observed_qualifications VALUES (%s,%s,%s,%s,%s,'profile',%s,'trusted-fixture','evidence',%s,clock_timestamp(),%s,false,NULL)''',
                (sub['qualification_ref'],s.installation,s.environment,s.epoch,json.dumps(sub),'e'*64,'f'*64,expires))
        r.people[role]=Identity(actor,cid,sub['family'],sub['failure_domain']);r.subjects[cid]=sub
        return cid
    r.enroll=enroll
    for role in ('author','test','review'):enroll(role)
    class Runner:
        def run(self,pub,raw,who,kept):
            return (Check('unit',pub.artifact_sha256,kept.put(b'environment'),kept.put(b'log'),('synthetic-check',),0 if r.status=='passed' else None,r.status,who),)
    r.broker=EvidenceBroker(kept,lambda token,role,pub:r.people[role],Runner())
    r.broker.submit('synthetic',pub,b'exact artifact')
    def capture(seal=True):
        for role in ('test','review'):r.broker.deliver('synthetic',role,r.pub)
        r.broker.tests('synthetic',r.pub)
        r.broker.review('synthetic',r.pub,verdict='approved',blocking_findings=(),report=b'review')
        if seal:r.broker.seal(r.pub,author_token='synthetic',review_tokens=('synthetic',))
    r.capture=capture
    r.observer=PublicationObserver(b,retained_root=kept.root,candidates=lambda scope,tasks:(Candidate(r.pub,r.people['author'].session,(r.people['review'].session,)),),policy=lambda pub,task:r.policy)
    return r


def observe(r,kind='quality'):
    return r.observer.read(kind,r.scope,'sha256:'+'a'*64,(r.anchor,),())


def receipt(r,host=None):
    gid=str(uuid4());proposal=str(uuid4());expires=datetime.now(timezone.utc)+timedelta(hours=1);pub=r.pub
    work=host[0] if host else pub.task_id
    ctx=ActionContext(pub.principal_id,'codex' if host else 'publisher',pub.environment,host[0] if host else 'conversation',host[1] if host else 'turn','dispatch',1,expires,'policy','role','private','budget',(gid,),work)
    intent=EffectIntent(pub.operation_id,pub.request,grant_id=gid,proposal_id=proposal,expected_target_version=pub.target_version)
    grant=GrantDefinition(gid,pub.principal_id,pub.environment,ctx.conversation_id,(ctx.turn_id,),(ctx.actor_id,),'policy','artifact.publish',1,(pub.request.arguments_sha256,),1,expires,work_id=work,proposal_id=proposal,approved_operation_id=pub.operation_id,approval_expires_at=datetime.now(timezone.utc)+timedelta(minutes=5),expected_target_version=pub.target_version)
    store=GrantStore({'artifact.publish':CapabilityRule(1,True,True)})
    r.c.autocommit=False
    try:
        with r.c:
            store.issue(r.c,grant)
            with r.c.cursor() as cur:cur.execute('INSERT INTO guild.mc_grant_epochs VALUES (%s,%s,%s,%s)',(gid,pub.installation_id,pub.environment,pub.restore_epoch))
            store.prepare_effect(r.c,ctx,intent,current_policy_version='policy')
    finally:r.c.autocommit=True
    doc=dict(publication=asdict(pub),context={**asdict(ctx),'expires_at':expires.isoformat()},grant_id=gid,proposal_id=proposal,target_version=pub.target_version)
    r.kept.bind(pub.scope[:2],'operation',pub.operation_id,encoded(doc))


def test_authenticated_quality_and_no_host_publisher_receipt(pubrig):
    r=pubrig;r.capture();receipt(r)
    q=observe(r).records[0]
    assert q['quality_state']=='passed' and q['current_evidence_eligibility']=='qualified' and q['dispatch_authorization']=='unknown'
    out=observe(r,'effects');p=out.records[0]
    assert p['origin']=='publisher' and 'attempt_id' not in p and p['state']=='prepared'
    assert any(d['origin']=='pre_receipt' and d['state']=='not_indexed' for d in out.coverage_details)


@pytest.mark.parametrize('status',['failed','timed_out','output_limit'])
def test_preseal_negative_checks_remain_visible(pubrig,status):
    r=pubrig;r.status=status;r.capture(seal=False)
    row=observe(r).records[0]
    assert row['checks'][0]['status']==status and row['quality_state']=='not_passed'
    assert observe(r,'effects').records==()


def test_missing_checks_and_review_remain_visible(pubrig):
    row=observe(pubrig).records[0]
    assert row['checks']==[] and row['reviews']==[] and row['quality_state']=='not_passed'


def test_expired_reviewer_keeps_historical_success(pubrig):
    r=pubrig;r.capture()
    with r.c.cursor() as cur:cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE role='reviewer'")
    row=observe(r).records[0]
    assert row['quality_state']=='passed' and row['current_evidence_eligibility']=='invalidated'


def test_assignment_swap_invalidates_current_evidence(pubrig):
    r=pubrig;r.capture();r.anchor=replace(r.anchor,assignments=())
    assert observe(r).records[0]['current_evidence_eligibility']=='invalidated'


def test_runtime_identity_not_independent_even_different_uuid(pubrig):
    r=pubrig;r.capture();a=r.subjects[r.people['author'].session];review=r.subjects[r.people['review'].session]
    for k in ('runtime_id','instance_id','session_key'):review[k]=a[k]
    with r.c.cursor() as cur:cur.execute("UPDATE guild.mc_runtime_enrollments SET subject=%s,runtime_id=%s,instance_id=%s,session_key=%s WHERE role='reviewer'",(json.dumps(review),review['runtime_id'],review['instance_id'],review['session_key']))
    row=observe(r).records[0]
    assert not row['independent'] and row['quality_state']=='not_passed'


def test_current_adopter_old_revoked_prior_epoch_origin(pubrig):
    r=pubrig;old=r.people['author'].session;epoch=str(uuid4())
    with r.c.cursor() as cur:
        cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (%s,%s,%s)',(r.scope.installation,r.scope.environment,epoch))
        cur.execute('UPDATE guild.mc_runtime_enrollments SET restore_epoch=%s,revoked_at=clock_timestamp() WHERE credential_id=%s',(epoch,old))
    r.enroll('author');r.pub=replace(r.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()))
    r.broker.deliver('synthetic','author',r.pub);r.broker.adopt('synthetic',r.pub,report=b'adoption');r.capture()
    row=observe(r).records[0]
    assert row['original_author_ref']==old and row['author_ref']!=old and row['quality_state']=='passed'


@pytest.mark.parametrize('bad',['consumption','request','epoch','artifact'])
def test_receipt_or_retained_mismatch_held(pubrig,bad):
    r=pubrig;r.capture();receipt(r)
    with r.c.cursor() as cur:
        if bad=='consumption':cur.execute('DELETE FROM guild.mc_action_grant_consumptions')
        elif bad=='request':cur.execute("UPDATE guild.mc_action_receipts SET request_digest=%s",('0'*64,))
        elif bad=='epoch':cur.execute('UPDATE guild.mc_installations SET restore_epoch=%s',(str(uuid4()),))
    if bad=='artifact':
        path=r.kept.root/'objects'/r.pub.artifact_sha256;path.chmod(0o600);path.write_bytes(b'corrupt')
        with pytest.raises(Exception):observe(r)
    elif bad=='epoch':
        with pytest.raises(Exception):observe(r,'effects')
    else:
        out=observe(r,'effects')
        assert not out.records and next(d for d in out.coverage_details if d['origin']=='publisher')['state']=='unknown'


def test_bounds_and_symlink_never_repaired(pubrig,tmp_path):
    r=pubrig;r.capture();before={p:p.read_bytes() for p in r.kept.root.rglob('*') if p.is_file()}
    observe(r);assert {p:p.read_bytes() for p in before}==before
    with pytest.raises(Exception):PassiveRetained(r.kept.root,max_bytes=1).get(r.pub.artifact_sha256)
    r.observer.candidates=lambda scope,tasks:tuple(Candidate(r.pub,r.people['author'].session,(r.people['review'].session,)) for _ in range(101))
    with pytest.raises(Unavailable):observe(r)


def test_assignment_formulas_match_existing_publisher(pubrig):
    from core.agent_publisher.enrolled import assignment
    r=pubrig
    journal=SimpleNamespace(read=lambda path:r.task)
    for role in ('author','test','review','publisher','verifier'):
        seat,ref=assignment(journal,r.pub,role,'personal',executing=False)
        anchor=next(a for a in r.anchor.assignments if a.role==role and a.scheme=='publisher-assignment/1')
        assert (anchor.seat,anchor.assignment_ref)==(seat,ref)


def test_observations_validate_strict_schema(pubrig):
    from jsonschema import Draft202012Validator
    from services.partnership_tasks.agent_work_view import schema
    r=pubrig;r.capture();receipt(r)
    for kind in ('effects','quality'):
        for row in observe(r,kind).records:Draft202012Validator(schema('seat-health')['$defs'][kind]).validate(row)


@pytest.mark.parametrize('malformed',['empty_command','extra','blocking_type'])
def test_malformed_positive_evidence_never_passes(pubrig,malformed):
    r=pubrig
    for role in ('test','review'):r.broker.deliver('synthetic',role,r.pub)
    if malformed=='blocking_type':
        r.broker.tests('synthetic',r.pub)
        row=dict(artifact_sha256=r.pub.artifact_sha256,reviewer=asdict(r.people['review']),verdict='approved',blocking_findings=[7],report_sha256=r.kept.put(b'review'))
        r.kept.bind(r.pub.scope[:2],'review',[r.pub.quality_ref,r.people['review'].session],encoded(row))
    else:
        row=asdict(Check('unit',r.pub.artifact_sha256,r.kept.put(b'env'),r.kept.put(b'log'),() if malformed=='empty_command' else ('check',),0,'passed',r.people['test']))
        if malformed=='extra':row['injected']='field'
        r.kept.bind(r.pub.scope[:2],'tests',r.pub.quality_ref,encoded([row]))
    with pytest.raises(Unavailable):observe(r)


def test_revoke_during_retained_read_revalidates(pubrig,monkeypatch):
    r=pubrig;r.capture();get=PassiveRetained.get;done=[]
    def read(self,sha):
        raw=get(self,sha)
        if raw==b'log' and not done:
            done.append(True)
            with r.c.cursor() as cur:cur.execute("UPDATE guild.mc_runtime_enrollments SET revoked_at=clock_timestamp() WHERE role='author'")
        return raw
    monkeypatch.setattr(PassiveRetained,'get',read)
    assert observe(r).records[0]['current_evidence_eligibility']=='invalidated'


def test_positive_eligibility_expiry_clips_envelope(pubrig):
    r=pubrig;r.capture();expiry=datetime.now(timezone.utc)+timedelta(seconds=3)
    with r.c.cursor() as cur:cur.execute('UPDATE guild.mc_runtime_enrollments SET expires_at=%s',(expiry,))
    result=observe(r)
    assert datetime.fromisoformat(result.expires_at)<=expiry


def test_exact_publication_target_version_required(pubrig):
    r=pubrig;r.capture();receipt(r)
    row=r.observer._receipts
    with r.pin.transaction(r.scope) as cur:data=row(cur,r.scope,{r.pub.task_id:r.anchor})[0]
    doc=json.loads(r.kept.resolve(r.pub.scope[:2],'operation',r.pub.operation_id))
    changed=replace(r.pub,target_version='different-version')
    with pytest.raises(Unavailable):r.observer._receipt(data,doc,changed,r.scope)


@pytest.mark.parametrize('bad',[None,'conversation','definition'])
def test_host_effect_exact_context_and_grant(pubrig,pg,bad):
    from tests.partnership.test_agent_work_pg import seed
    r=pubrig;_,ids=seed(pg);a=pg[-1];receipt(r,host=(a.card_id,ids[0]))
    if bad:
        with r.c.cursor() as cur:
            if bad=='conversation':cur.execute("UPDATE guild.mc_action_receipts SET conversation_id='unrelated'")
            else:cur.execute("UPDATE guild.mc_action_grants SET definition_digest=%s WHERE definition->>'capability'='artifact.publish'",('0'*64,))
    if bad:
        with pytest.raises(Exception):r.observer._host(r.scope,'query',(r.anchor,),(a,))
    else:assert r.observer._host(r.scope,'query',(r.anchor,),(a,))[0]['origin']=='host_delegation'


def test_later_candidate_revocation_invalidates_earlier(pubrig,monkeypatch):
    r=pubrig;r.capture();first=r.pub
    r.pub=replace(r.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()))
    r.broker.submit('synthetic',r.pub,b'exact artifact');r.capture();second=r.pub
    r.observer.candidates=lambda scope,tasks:tuple(Candidate(p,r.people['author'].session,(r.people['review'].session,)) for p in (first,second))
    resolve=PassiveRetained.resolve;done=[]
    def read(self,scope,kind,ref):
        raw=resolve(self,scope,kind,ref)
        if kind=='tests' and ref==second.quality_ref and not done:
            done.append(True)
            with r.c.cursor() as cur:cur.execute("UPDATE guild.mc_runtime_enrollments SET revoked_at=clock_timestamp() WHERE role='author'")
        return raw
    monkeypatch.setattr(PassiveRetained,'resolve',read)
    rows=observe(r).records
    assert len(rows)==2 and all(row['current_evidence_eligibility']=='invalidated' for row in rows)


def test_host_actor_must_match_attempt_even_multi_actor_grant(pubrig,pg):
    from tests.partnership.test_agent_work_pg import seed
    from core.minimoi_actions.grants import _decode
    r=pubrig;_,ids=seed(pg);a=pg[-1];receipt(r,host=(a.card_id,ids[0]))
    with r.c.cursor() as cur:
        cur.execute("SELECT definition FROM guild.mc_action_grants WHERE definition->>'capability'='artifact.publish'")
        grant=replace(_decode(cur.fetchone()[0]),actor_ids=('codex','publisher'))
        cur.execute('UPDATE guild.mc_action_grants SET definition=%s,definition_digest=%s WHERE grant_id=%s',(grant.encoded,grant.digest,grant.grant_id))
        cur.execute("UPDATE guild.mc_action_receipts SET actor_id='publisher'")
    with pytest.raises(Unavailable):r.observer._host(r.scope,'query',(r.anchor,),(a,))


def test_receipt_truth_does_not_require_sealed_quality_discovery(pubrig):
    r=pubrig;receipt(r) # no sealed quality: observation must not invent it or hide receipt
    r.observer.candidates=lambda scope,tasks:()
    out=observe(r,'effects')
    assert len(out.records)==1 and out.records[0]['origin']=='publisher'
    assert out.records[0]['state']=='prepared'


def test_valid_host_survives_invalid_publisher_origin(pubrig,pg):
    from tests.partnership.test_agent_work_pg import seed
    r=pubrig;_,ids=seed(pg);a=pg[-1];receipt(r,host=(a.card_id,ids[0]))
    r.pub=replace(r.pub,operation_id=str(uuid4()));receipt(r)
    with r.c.cursor() as cur:cur.execute('UPDATE guild.mc_action_receipts SET request_digest=%s WHERE work_id=%s',('0'*64,r.pub.task_id))
    out=r.observer.read('effects',r.scope,'query',(r.anchor,),(a,))
    assert len(out.records)==1 and out.records[0]['origin']=='host_delegation'
    assert next(d for d in out.coverage_details if d['origin']=='publisher')['state']=='unknown'
