"""Actual authenticated writer -> passive canonical discovery -> board evidence."""
from dataclasses import replace
import json
from pathlib import Path
import pytest
from core.canonical_json import digest
from services.partnership_tasks.agent_work_sources import Scope,TaskAnchor
from services.partnership_tasks.agent_work_assignments import assignments
from services.partnership_tasks.agent_work_pg import CurrentPin
from services.partnership_tasks.agent_work_candidates import CanonicalCandidates
from services.partnership_tasks.agent_work_journal import Unavailable
from services.partnership_tasks.agent_work_pg_observer import PostgresObserver
from services.partnership_tasks.agent_work_publication import PublicationObserver
from services.partnership_tasks.publication_candidates import KIND
from tests.agent_publisher_runtime.test_broker import installed,candidate
from tests.agent_publisher_runtime.test_installation import installation
from tests.partnership.test_agent_work_publication import pubrig,pg,DSN

pytestmark=pytest.mark.skipif(not DSN,reason='guarded disposable PG required')


def setup(r):
    p=r.pub;scope=Scope(p.installation_id,p.environment,p.restore_epoch,p.principal_id,('personal',))
    pin=CurrentPin(r.connect,installation=p.installation_id,environment=p.environment,epoch=p.restore_epoch,principal=p.principal_id)
    row=r.svc.get('task',p.task_id,'tok-principal')
    task=TaskAnchor(p.task_id,row['revision'],row['fence_generation'],None,'personal','sha256:'+'a'*64,
                   tuple((a['digest'],tuple(x['digest'] for x in a['artifacts'])) for a in row['artifact_sets']),(),True,
                   assignments({},row))
    reader=CanonicalCandidates(r.svc.journal.root,pin)
    observer=PublicationObserver(PostgresObserver(pin,installation_visibility=lambda _:None),retained_root=r.kept.root,
                                 candidates=reader,policy=r.runtime.policy_projection)
    return scope,task,reader,observer


def snapshot(root):return {str(p.relative_to(root)):p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_pre_receipt_candidate_missing_then_failed_checks_visible(installed):
    r=installed;candidate(r);scope,task,reader,observer=setup(r);before=snapshot(r.svc.journal.root)
    assert reader(scope,(task,))[0].publication==r.pub
    q=observer.read('quality',scope,'query',(task,),())
    assert q.records[0]['quality_state']=='not_passed' and q.records[0]['checks']==[]
    assert dict(origin='pre_receipt',state='observed',reason='completed_canonical_candidates_current_epoch') in q.coverage_details
    assert observer.read('effects',scope,'query',(task,),()).records==()
    assert snapshot(r.svc.journal.root)==before
    from core.agent_publisher.local_checks import LocalChecks
    r.broker._broker.test_runner=LocalChecks({'unit':('/usr/bin/false',)},timeout=2)
    candidate(r).tests()
    q=observer.read('quality',scope,'query',(task,),())
    assert q.records[0]['checks'][0]['status']=='failed'


def test_empty_canonical_coverage_is_observed_not_fake_readiness(installed):
    r=installed;scope,task,reader,observer=setup(r)
    assert reader(scope,(task,))==()
    out=observer.read('quality',scope,'query',(task,),())
    assert out.records==() and any(d['origin']=='pre_receipt' and d['state']=='observed' for d in out.coverage_details)


@pytest.mark.parametrize('damage',['torn','pending'])
def test_torn_or_pending_stream_held_without_recovery(installed,damage):
    r=installed;candidate(r);scope,task,reader,observer=setup(r);path=r.svc.journal.root/'journal/journal.jsonl'
    raw=path.read_bytes();lines=raw.splitlines(True)
    path.write_bytes(raw+b'{"t":' if damage=='torn' else b''.join(lines[:-1]))
    before=snapshot(r.svc.journal.root)
    with pytest.raises(Unavailable):reader(scope,(task,))
    out=observer.read('effects',scope,'query',(task,),())
    assert any(d['origin']=='pre_receipt' and d['state']=='unknown' for d in out.coverage_details)
    assert snapshot(r.svc.journal.root)==before


@pytest.mark.parametrize('change',['scope','revision','bounds'])
def test_scope_stale_anchor_and_bounds_fail_whole_category(installed,change):
    r=installed;candidate(r);scope,task,reader,_=setup(r)
    if change=='scope':scope=replace(scope,read_scopes=('shared:other',))
    elif change=='revision':task=replace(task,revision=task.revision+1)
    else:reader.MAX_CANDIDATES=0
    with pytest.raises(Unavailable):reader(scope,(task,))


def test_other_principal_does_not_discover_candidates(installed):
    r=installed;candidate(r);scope,task,reader,_=setup(r)
    with pytest.raises(Unavailable):reader(replace(scope,principal='other'),(task,))


@pytest.mark.parametrize('field',['command_sha256','request_sha256'])
def test_hash_valid_journal_with_bad_candidate_binding_is_unknown(installed,field):
    r=installed;candidate(r);scope,task,reader,_=setup(r);path=r.svc.journal.root/'journal/journal.jsonl'
    rows=[json.loads(line) for line in path.read_bytes().splitlines()];previous=rows[0]['prev_hash']
    for row in rows:
        if row.get('kind')==KIND and row.get('t')=='completed':row['publication_candidate'][field]='0'*64
        row['prev_hash']=previous;row['hash']=digest({k:v for k,v in row.items() if k!='hash'});previous=row['hash']
    path.write_text(''.join(json.dumps(row,separators=(',',':'),sort_keys=True)+'\n' for row in rows))
    before=snapshot(r.svc.journal.root)
    with pytest.raises(Unavailable):reader(scope,(task,))
    assert snapshot(r.svc.journal.root)==before


def test_different_qualified_tester_cannot_replace_canonical_selection(installed):
    from datetime import datetime,timedelta,timezone
    from uuid import uuid4
    from core.minimoi_actions.enrollment import Subject,EnrollmentStore
    from core.minimoi_actions.qualification import QualificationStore
    from core.agent_publisher.retained import EvidenceBroker
    from core.agent_publisher.local_checks import LocalChecks
    r=installed;candidate(r);scope,task,reader,observer=setup(r)
    with r.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT subject FROM guild.mc_runtime_enrollments WHERE credential_id=%s',(r.ids['test'],))
        original=Subject(**cur.fetchone()[0]);subject=replace(original,runtime_id='second-test-runtime',instance_id='second-test-instance',session_key='second-test-session',qualification_ref='qualification-'+str(uuid4()))
        now=datetime.now(timezone.utc)
        QualificationStore().record(conn,r.installation.pin,subject,profile='profile',runtime_digest='e'*64,observer='independent-observer',evidence_ref='synthetic-second-test',evidence=b'synthetic only',observed_at=now,expires_at=now+timedelta(minutes=5))
        issued=EnrollmentStore().issue(conn,r.installation.pin,subject,expires_at=now+timedelta(minutes=5))
    # Same actual authority, current assignment and valid qualification, but the
    # credential is NOT the immutable candidate-selected tester.
    broker=EvidenceBroker(r.kept,r.authority.resolve,LocalChecks({'unit':('/usr/bin/true',)},timeout=2))
    broker.deliver(issued.token,'test',r.pub);broker.tests(issued.token,r.pub)
    with pytest.raises(Unavailable,match='candidate_test_identity'):observer.read('quality',scope,'query',(task,),())


def test_original_producer_selector_is_not_discarded(installed):
    from uuid import uuid4
    r=installed;candidate(r);scope,task,reader,observer=setup(r)
    selected=reader(scope,(task,))[0]
    assert selected.original_author_id==r.ids['author'] and selected.test_id==r.ids['test']
    # Exercise equality enforcement separately from canonical command validation.
    observer.candidates=lambda *args:(replace(selected,original_author_id=str(uuid4())),)
    with pytest.raises(Unavailable,match='candidate_original_author'):observer.read('quality',scope,'query',(task,),())
