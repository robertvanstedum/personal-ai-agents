"""Synthetic acknowledged-state fixtures: barrier tests, NOT prepare/ACK proof."""
from copy import deepcopy
import pytest
from core.canonical_json import digest
from services.partnership_tasks import contracts
from services.partnership_tasks.journal import Plan, Write, Refused
from services.partnership_tasks.question_service import pending_resume, protect
from services.partnership_tasks.service import _Planner
from tests.partnership.synth import Flow, service, cmd, ref
from tests.partnership.test_journal import evidence

BARRIER=dict(operation_id='OB-qresume-'+'a'*40,prepare_receipt_digest='sha256:'+'b'*64)

def seed(svc,tid):
    """Install a synthetic ACK state through real Journal solely for guard tests."""
    p='tasks/'+tid+'.json';t=svc.get('task',tid,'tok-principal')
    t=dict(t,pending_question_resume=deepcopy(BARRIER),revision=t['revision']+1)
    result=svc.journal.run('cmd-synthetic-barrier-'+tid,digest(t),lambda:Plan([Write(p,t)],t['revision'],'task.transition',evidence([p])))
    assert result['outcome']=='accepted'
    return t

@pytest.fixture
def rig(tmp_path):
    svc=service(tmp_path);f=Flow(svc);tid=f.promoted_task();seed(svc,tid)
    return svc,f,tid

def test_dispatch_submitted_barrier_refuses(rig):
    svc,f,tid=rig;t=svc.get('task',tid,'tok-principal')
    assert svc.dispatch_check(tid,t['fence_generation'],t['interpretation_ref'],'tok-mc')['code']=='question_resume_pending'

def test_working_and_new_admission_refuse(rig):
    svc,f,tid=rig
    result=f.transition(tid,'working',evidence=[ref('harness','not-a-permit')])
    assert result['code']=='question_resume_pending'
    t=svc.get('task',tid,'tok-principal')
    body=dict(operation_id='OB-new-admission',bundle_digest='sha256:'+'c'*64,bundle_ref=ref('harness','new-card'),fence_generation=t['fence_generation'])
    result=svc.submit(cmd('task.request_admission','task',tid,body,expected=t['revision']),'tok-mc')
    assert result['code']=='question_resume_pending',result

def test_terminal_fact_allowed_but_reopen_barred(rig):
    svc,f,tid=rig
    assert f.transition(tid,'failed',reason='Actual failure',evidence=[ref('harness','fact')])['outcome']=='accepted'
    t=svc.get('task',tid,'tok-principal');assert t['pending_question_resume']==BARRIER
    r=svc.submit(cmd('task.reopen','task',tid,dict(reason='Try again'),expected=t['revision']),'tok-principal')
    assert r['code']=='question_resume_pending',r

def test_ancestor_barrier_refuses_child_dispatch(tmp_path):
    svc=service(tmp_path);f=Flow(svc);tid=f.promoted_task()
    f.transition(tid,'working',evidence=[ref('harness','pickup')])
    from tests.partnership.test_parent_child import delegate
    assert delegate(svc,tid)['outcome']=='accepted'
    seed(svc,tid);t=svc.get('task','TK-syn-0001c1','tok-principal')
    assert svc.dispatch_check(t['task_id'],t['fence_generation'],t['interpretation_ref'],'tok-worker')['code']=='question_resume_pending'

def test_barrier_schema_closed():
    assert not contracts.errors('records','pending_question_resume',BARRIER)
    assert contracts.errors('records','pending_question_resume',dict(BARRIER,activated=True))
    assert contracts.errors('records','pending_question_resume',dict(BARRIER,operation_id='arbitrary'))

def test_cannot_erase_barrier_or_write_authority_as_facts(rig):
    svc,f,tid=rig;t=svc.get('task',tid,'tok-principal')
    c=cmd('task.record_review','task',tid,{},expected=t['revision'])
    b=svc.bindings.resolve('tok-mc',svc._clock());p=_Planner(svc,c,b)
    def check():
        removed=dict(t);removed.pop('pending_question_resume')
        with pytest.raises(Refused,match='question_resume_pending'):protect(p,[('tasks/'+tid+'.json',removed)])
        changed=dict(t,fence_generation=t['fence_generation']+1)
        with pytest.raises(Refused,match='question_resume_pending'):protect(p,[('tasks/'+tid+'.json',changed)])
        assert protect(p,[('tasks/'+tid+'.json',dict(t))])
    svc.journal.view(check)

@pytest.mark.parametrize('change',[
    {'task_id':'TK-other'}, {'environment':'prod'}, {'data_scope':'shared:other'},
    {'principal':'forged'}, {'principal_id':'forged'},
])
def test_mismatched_ancestry_refuses_even_with_child_barrier(tmp_path,change):
    svc=service(tmp_path);f=Flow(svc);tid=f.promoted_task()
    parent=svc.get('task',tid,'tok-principal')
    child=dict(parent,task_id='TK-child',parent_ref=tid,pending_question_resume=deepcopy(BARRIER))
    class ReadOnlyFixture:
        def read(self,path):
            assert path=='tasks/'+tid+'.json'
            return dict(parent,**change)
    with pytest.raises(Refused,match='question_ancestry_invalid'):
        pending_resume(ReadOnlyFixture(),child)

@pytest.mark.parametrize('parent', ['missing','cycle','invalid-path'])
def test_missing_cyclic_or_unsafe_ancestry_refuses(tmp_path,parent):
    svc=service(tmp_path);f=Flow(svc);tid=f.promoted_task()
    t=svc.get('task',tid,'tok-principal')
    t=dict(t,parent_ref='../escape' if parent=='invalid-path' else tid)
    class ReadOnlyFixture:
        def read(self,path):return None if parent=='missing' else t
    with pytest.raises(Refused,match='question_ancestry_invalid'):
        pending_resume(ReadOnlyFixture(),t)
