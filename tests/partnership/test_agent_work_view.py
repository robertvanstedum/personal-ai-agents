from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from core.canonical_json import digest
from services.partnership_tasks.agent_work_view import AgentWorkView,Changed
from services.partnership_tasks.agent_work_journal import Unavailable
from services.partnership_tasks.agent_work_sources import Observation
from services.partnership_tasks.http_api import create_app
from tests.partnership.synth import service,Flow,cmd
from tests.partnership.test_http_api import OwnerClient,KEY,Spend

NOW=datetime(2026,11,4,16,tzinfo=timezone.utc)


def rig(tmp_path,**kwargs):
    svc=service(tmp_path/'tasks');flow=Flow(svc);tid=flow.promoted_task()
    view=AgentWorkView(svc,installation='synthetic-install',epoch='epoch-1',principal='principal',scope_guard=lambda _:True,clock=lambda:NOW,**kwargs)
    return SimpleNamespace(svc=svc,flow=flow,tid=tid,view=view)


def files(root):return {p.relative_to(root).as_posix():p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_board_trace_actual_journal_and_no_default_ready(tmp_path):
    r=rig(tmp_path);before=files(r.svc.journal.root)
    board=r.view.read('tok-cos');trace=r.view.read('tok-cos',task_id=r.tid)
    assert len(board['tasks']['items'])==1 and board['tasks']['items'][0]['task_id']==r.tid
    assert not board['complete'] and all(v['state']=='unknown' for v in board['sources'].values())
    assert {x['kind'] for x in trace['trace']['records']['items']} >= {'tasks','requests','interpretations','source_events','assignments'}
    assert any(e['kind']=='request.promote' for e in trace['trace']['events']['items'])
    assert files(r.svc.journal.root)==before


def test_scope_missing_and_wrong_principal_env_epoch(tmp_path):
    r=rig(tmp_path)
    assert r.view.read('tok-peer',task_id=r.tid) is None
    assert r.view.read('tok-peer',task_id='TK-absent') is None
    assert r.view.read('tok-peer')['tasks']['items']==[]
    for token in ('tok-expired','tok-revoked','missing'):
        with pytest.raises(PermissionError):r.view.read(token)
    r.view.principal='other'
    with pytest.raises(PermissionError):r.view.read('tok-cos')
    r.view.principal='principal';r.view.scope_guard=lambda _:False
    with pytest.raises(Unavailable):r.view.read('tok-cos')


def test_snapshot_pages_scope_binding_changed_and_no_global_head(tmp_path):
    r=rig(tmp_path);r.flow.promoted_task('0002')
    first=r.view.read('tok-cos',limit=1);cursor=first['tasks']['next_cursor']
    second=r.view.read('tok-cos',limit=1,cursor=cursor)
    assert second['tasks']['items'][0]['task_id']!=first['tasks']['items'][0]['task_id']
    with pytest.raises(Changed):r.view.read('tok-peer',limit=1,cursor=cursor)
    r.flow.promoted_task('0003')
    with pytest.raises(Changed):r.view.read('tok-cos',cursor=cursor)
    assert 'seq' not in first and 'head' not in first


def test_read_does_not_recover_or_mutate_torn_or_pending_journal(tmp_path):
    r=rig(tmp_path)
    from services.partnership_tasks.journal import JOURNAL
    path=r.svc.journal.root/JOURNAL
    original=path.read_bytes()
    path.write_bytes(original+b'{"partial":')
    before=files(r.svc.journal.root)
    with pytest.raises(Unavailable):r.view.read('tok-cos')
    assert files(r.svc.journal.root)==before
    rows=original.splitlines(True)
    assert json.loads(rows[-1])['t']=='completed'
    path.write_bytes(b''.join(rows[:-1]))
    before=files(r.svc.journal.root)
    with pytest.raises(Unavailable,match='recovery'):r.view.read('tok-cos')
    assert files(r.svc.journal.root)==before


def test_tampered_document_held_not_repaired(tmp_path):
    r=rig(tmp_path);path=r.svc.journal.root/'tasks'/(r.tid+'.json')
    d=json.loads(path.read_text());d['outcome']='tampered';path.write_text(json.dumps(d))
    before=files(r.svc.journal.root)
    with pytest.raises(Unavailable):r.view.read('tok-cos')
    assert files(r.svc.journal.root)==before


def test_changed_during_observer_read_rejected(tmp_path):
    r=rig(tmp_path)
    class Observer:
        done=False
        def read(self,*_):
            if not self.done:
                self.done=True;r.flow.promoted_task('0002')
            raise RuntimeError('sensitive observer error')
    r.view.observer=Observer()
    with pytest.raises(Changed):r.view.read('tok-cos')


class EmptyObserver:
    def read(self,kind,scope,query,tasks,admissions):
        return Observation(scope,query,'obs-1',NOW.isoformat(),(NOW+timedelta(seconds=10)).isoformat(),())


@pytest.mark.parametrize('bad',['scope','query','expired','extra','exception'])
def test_observer_substitution_expiry_and_secret_error_failclosed(tmp_path,bad):
    class Observer(EmptyObserver):
        def read(self,*args):
            o=super().read(*args)
            if bad=='scope':return replace(o,scope=replace(o.scope,epoch='old'))
            if bad=='query':return replace(o,query_digest='wrong')
            if bad=='expired':return replace(o,observed_at=(NOW-timedelta(seconds=20)).isoformat(),expires_at=(NOW-timedelta(seconds=1)).isoformat())
            if bad=='extra':return replace(o,records=({'secret':'must not expose'},))
            raise RuntimeError('secret=must-not-expose')
    r=rig(tmp_path,observer=Observer());out=r.view.read('tok-cos')
    assert not out['complete'] and not any(x['records'] for x in out['sources'].values())
    assert 'must-not-expose' not in json.dumps(out)


def test_scope_revocation_after_external_read(tmp_path):
    r=rig(tmp_path)
    class Observer(EmptyObserver):
        def read(self,*args):
            out=super().read(*args);r.view.scope_guard=lambda _:False;return out
    r.view.observer=Observer()
    with pytest.raises(Unavailable):r.view.read('tok-cos')


def test_http_additive_owner_auth_query_and_disabled(tmp_path):
    r=rig(tmp_path)
    def client(view):return OwnerClient(create_app(r.svc,owner_key=KEY,owner_env='test',owner_subject='owner:1',spend=Spend(),agent_work_view=view).test_client())
    c=client(r.view)
    assert c.get('/v2/agent-work',headers={'Authorization':'Bearer tok-principal'}).status_code==200
    assert c.get('/v2/agent-work',headers={'Authorization':'Bearer tok-principal','X-Unsigned':'1'}).status_code==401
    assert c.get('/v2/agent-work?principal=other',headers={'Authorization':'Bearer tok-cos'}).status_code==400
    assert c.get('/v2/agent-work?limit=1&limit=2',headers={'Authorization':'Bearer tok-cos'}).status_code==400
    assert c.get('/v2/agent-work/tasks/'+r.tid,headers={'Authorization':'Bearer tok-peer'}).status_code==404
    assert client(None).get('/v2/agent-work',headers={'Authorization':'Bearer tok-cos'}).status_code==503
    assert c.get('/v1/records/task/'+r.tid,headers={'Authorization':'Bearer tok-cos'}).status_code==200


def test_revocation_inside_final_scan_prevents_disclosure(tmp_path):
    r=rig(tmp_path);original=r.journal if hasattr(r,'journal') else r.view.journal.read;calls=[0]
    def read():
        out=original();calls[0]+=1
        if calls[0]==2:r.view.scope_guard=lambda _:False
        return out
    r.view.journal.read=read
    with pytest.raises(Unavailable):r.view.read('tok-cos')


def test_actual_card_attempt_effect_exact_join_and_substitution(tmp_path):
    from tests.partnership.test_outbox import _admit_with_card,_card
    r=rig(tmp_path);response,compiled=_admit_with_card(r.svc,r.tid,_card())
    assert response['outcome']=='accepted'
    class Observer(EmptyObserver):
        bad=False
        def read(self,kind,scope,query,tasks,admissions):
            from dataclasses import asdict
            o=super().read(kind,scope,query,tasks,admissions)
            if kind=='attempts':
                a=asdict(admissions[0]);a['card_id']='C-substituted' if self.bad else a['card_id']
                return replace(o,records=(dict(a,id='attempt-1',generation=1,actor='fakework',state='running',observed_start=NOW.isoformat(),heartbeat_at=NOW.isoformat(),progress_at=None,accepted=True,receipt_ref=None),))
            if kind=='effects':return replace(o,records=(dict(id='effect-1',task_id=r.tid,admission_id=admissions[0].operation_id,attempt_id='attempt-1',data_scope='personal',state='unknown',target_kind='push',receipt_ref=None),))
            return o
    observer=Observer();r.view.observer=observer
    out=r.view.read('tok-mc',task_id=r.tid)
    assert out['journal_operations']['items'][0]['card_id']==compiled.card_id
    assert out['sources']['attempts']['records'][0]['id']=='attempt-1'
    assert out['sources']['effects']['records'][0]['state']=='unknown'
    observer.bad=True;out=r.view.read('tok-mc',task_id=r.tid)
    assert out['sources']['attempts']['reason']=='join_mismatch'
    assert out['sources']['effects']['reason']=='join_mismatch'


def test_actual_terminal_return_receipt_not_inferred_from_completion(tmp_path,monkeypatch):
    from tests.partnership import synth
    from tests.partnership.test_terminal_return import setup,terminal,drain,cmd as dev_cmd
    monkeypatch.setattr(synth,'cmd',dev_cmd)
    r=setup(tmp_path);row=terminal(r)[0]
    view=AgentWorkView(r.svc,installation='install',epoch='epoch',principal='principal',scope_guard=lambda _:True,clock=lambda:NOW)
    before=files(r.svc.journal.root)
    first=view.read('tok-cos',task_id='TK-terminal')
    returned=next(o for o in first['journal_operations']['items'] if o['operation']=='publish_return')
    assert returned['state']=='pending' and not returned['receipt_verified']
    assert returned['packet_kind']=='task_terminal_status' and returned['source_ref']['id']==r.source['id']
    assert files(r.svc.journal.root)==before
    assert drain(r,row)=='acknowledged'
    out=view.read('tok-cos',task_id='TK-terminal')
    returned=next(o for o in out['journal_operations']['items'] if o['operation']=='publish_return')
    assert returned['receipt_verified'] and returned['receipt']['digest']==row['bundle_digest']
    assert out['sources']['effects']['state']=='unknown'


def test_large_operation_history_pages_instead_of_refusing(tmp_path):
    from tests.partnership.test_outbox import request_admission
    r=rig(tmp_path)
    # Actual journal writer, no injected projection rows.
    for task in range(5):
        tid=r.tid if task==0 else r.flow.promoted_task(f'page{task}')
        for i in range(41):
            result=request_admission(r.svc,tid,op=f'OB-history-{task}-{i:04d}')
            assert result['outcome']=='accepted',result
    out=r.view.read('tok-mc',limit=100)
    seen=[]
    while True:
        seen.extend(x['operation_id'] for x in out['journal_operations']['items'])
        cursor=out['journal_operations']['next_cursor']
        if cursor is None:break
        out=r.view.read('tok-mc',limit=100,cursor=cursor)
    assert len(seen)==205 and len(set(seen))==205


@pytest.mark.parametrize('gate,expected',[('ok','ready'),('expired','unknown/stale'),('busy','busy'),('paused','paused/blocked'),('provider','paused/blocked'),('missing','unknown/stale'),('aged','ready')])
def test_seat_derived_readiness_freshness_not_envelope_only(tmp_path,gate,expected):
    class Observer(EmptyObserver):
        def read(self,kind,*args):
            o=super().read(kind,*args)
            if kind!='seats':return o
            evidence={k:dict(observed_at=NOW.isoformat(),expires_at=(NOW+timedelta(seconds=5)).isoformat()) for k in ('enrollment','qualification','capacity','control_probe','connection')}
            if gate=='expired':evidence['control_probe']['expires_at']=(NOW-timedelta(seconds=1)).isoformat()
            row=dict(id='seat-1',data_scope='personal',work_kind='build',configured=True,enrolled=True,qualified=True,capacity=0 if gate=='busy' else 1,
                paused=gate=='paused',connected=True,control_probe=None if gate=='missing' else True,provider='failed' if gate=='provider' else 'unverified',quota='unverified',reason='synthetic',enrollment_ref=dict(store='enrollment',id='credential-1',edition=None,digest=None),qualification_ref=dict(store='qualification',id='qualified-1',edition=None,digest=None),observed_at=(NOW-timedelta(seconds=9) if gate=='aged' else NOW).isoformat(),evidence=evidence)
            return replace(o,records=(row,))
    r=rig(tmp_path,observer=Observer());out=r.view.read('tok-cos')
    assert out['sources']['seats']['records'][0]['availability']==expected
    if gate=='ok':assert out['fresh_until']==(NOW+timedelta(seconds=5)).isoformat()
    if gate=='aged':assert out['fresh_until']==(NOW+timedelta(seconds=1)).isoformat()


def test_full_observation_content_binds_cursor_even_if_version_reused(tmp_path):
    r=rig(tmp_path);r.flow.promoted_task('0002')
    class Observer(EmptyObserver):
        changed=False
        def read(self,kind,*args):
            o=super().read(kind,*args)
            if kind=='operations' and self.changed:
                return replace(o,records=(dict(id='job-1',data_scope='personal',kind='maintenance',state='running',observed_at=NOW.isoformat(),evidence_ref=None),))
            return o
    observer=Observer();r.view.observer=observer;cursor=r.view.read('tok-cos',limit=1)['tasks']['next_cursor']
    observer.changed=True
    with pytest.raises(Changed):r.view.read('tok-cos',limit=1,cursor=cursor)


def test_bound_exceeded_and_symlink_do_not_write(tmp_path):
    r=rig(tmp_path);r.view.journal.MAX_ROWS=1;before=files(r.svc.journal.root)
    with pytest.raises(Unavailable):r.view.read('tok-cos')
    assert files(r.svc.journal.root)==before


def test_client_additive_get_and_snapshot_conflict():
    from services.partnership_tasks.client import TaskClient,TaskServiceRefused
    calls=[]
    class Session:
        code=200
        def request(self,method,url,**kwargs):
            calls.append((method,url));return SimpleNamespace(status_code=self.code,json=lambda:{'read':True})
    session=Session();client=TaskClient('http://synthetic.invalid','synthetic-token',session=session)
    assert client.agent_work(task_id='TK-test',limit=2,cursor='abc+/')=={'read':True}
    assert calls[-1]==('GET','http://synthetic.invalid/v2/agent-work/tasks/TK-test?limit=2&cursor=abc%2B%2F')
    session.code=409
    with pytest.raises(TaskServiceRefused):client.agent_work()


def test_quality_exact_artifact_and_independent_evidence(tmp_path):
    r=rig(tmp_path)
    from tests.partnership.synth import ref
    assert r.flow.transition(r.tid,'working',evidence=[ref('harness','synthetic-start')])['outcome']=='accepted'
    r.flow.ready_for_acceptance(r.tid)
    class Observer(EmptyObserver):
        wrong=False
        def read(self,kind,scope,query,tasks,admissions):
            o=super().read(kind,scope,query,tasks,admissions)
            if kind!='quality':return o
            t=tasks[0];set_digest,arts=t.artifact_sets[-1]
            ref=lambda id:dict(store='retained-evidence',id=id,edition='1',digest='sha256:'+'a'*64)
            row=dict(id='quality-1',task_id=t.task_id,data_scope=t.data_scope,task_revision=t.revision,fence_generation=t.fence_generation,
                artifact_set_digest=set_digest,artifact_digest='sha256:'+'0'*64 if self.wrong else arts[0],author_ref=ref('author-credential'),reviewer_ref=ref('reviewer-credential'),
                test_refs=[ref('check-1')],test_environment_digest='sha256:'+'b'*64,checks='passed',verdict='approved',blocking_findings=0,acceptance_ref=None)
            return replace(o,records=(row,))
    observer=Observer();r.view.observer=observer
    trace=r.view.read('tok-mc',task_id=r.tid)
    assert trace['sources']['quality']['state']=='observed'
    reviews=[x for x in trace['trace']['records']['items'] if x['kind']=='reviews']
    assert 'reviewer' in reviews[0]['summary']
    observer.wrong=True
    assert r.view.read('tok-mc')['sources']['quality']['reason']=='join_mismatch'


def test_lock_contention_does_not_create_or_modify_files(tmp_path):
    import fcntl,os
    from services.partnership_tasks.journal import LOCK
    r=rig(tmp_path);before=files(r.svc.journal.root)
    fd=os.open(r.svc.journal.root/LOCK,os.O_RDONLY)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);r.view.journal.MAX_SECONDS=0.01
        with pytest.raises(Unavailable,match='busy'):r.view.read('tok-cos')
    finally:os.close(fd)
    assert files(r.svc.journal.root)==before


def test_journal_environment_mismatch_not_disclosed(tmp_path):
    r=rig(tmp_path)
    # A different configured service environment over this root cannot expose its records.
    r.view.svc.environment='dev'
    key=next(k for k,b in r.svc.bindings._by_hash.items() if b.binding_id=='bind-cos')
    r.svc.bindings._by_hash[key]=replace(r.svc.bindings._by_hash[key],environment='dev')
    assert r.view.read('tok-cos')['tasks']['items']==[]


def test_secrets_in_authorized_source_text_redacted(tmp_path):
    r=rig(tmp_path);r.flow.source('SE-secret','password=do-not-echo')
    # Unrelated source cannot leak into selected trace; linked source is scrubbed too.
    r.flow.interpret('IN-secret',['SE-secret'],'password=do-not-echo')
    r.flow.adopt('IN-secret');r.flow.request('RQ-secret','SE-secret','password=do-not-echo',iid='IN-secret')
    r.flow.promote('RQ-secret','TK-secret')
    result=r.view.read('tok-cos',task_id='TK-secret')
    assert 'do-not-echo' not in json.dumps(result)
    assert '[credential removed]' in json.dumps(result)


def test_live_observer_timestamp_taken_during_read_is_valid(tmp_path):
    clock=[NOW]
    class Observer(EmptyObserver):
        def read(self,kind,scope,query,tasks,admissions):
            clock[0]+=timedelta(milliseconds=10)
            return Observation(scope,query,'obs-1',clock[0].isoformat(),(clock[0]+timedelta(seconds=10)).isoformat(),())
    r=rig(tmp_path,observer=Observer());r.view.clock=lambda:clock[0]
    assert all(s['state']=='observed' for s in r.view.read('tok-cos')['sources'].values())


from tests.partnership.test_helper_ask import rig as helper_fixture


def test_actual_helper_commit_remains_separate_from_terminal_status(helper_fixture,tmp_path):
    from tests.partnership.test_helper_return_commit import setup
    svc,wake,command=setup(helper_fixture,tmp_path)
    assert svc.submit(command,'tok-return')['outcome']=='accepted'
    view=AgentWorkView(svc,installation='install',epoch='epoch',principal='principal',scope_guard=lambda _:True,clock=lambda:NOW)
    result=view.read('tok-mc',task_id=wake['task_id'])
    returned=[x for x in result['journal_operations']['items'] if x['operation']=='publish_return']
    assert len(returned)==1 and returned[0]['packet_kind']=='helper_return_committed'
    assert returned[0]['receipt_verified'] is False



def test_pending_proposal_and_unpromoted_request_are_not_hidden(tmp_path):
    r=rig(tmp_path)
    r.flow.source('SE-pending','A proposed next task')
    r.flow.interpret('IN-pending',['SE-pending'],'A proposed next task')
    r.flow.request('RQ-pending','SE-pending','A bounded unanswered request')
    out=r.view.read('tok-cos')
    proposal=next(p for p in out['approvals']['items'] if p['id']=='IN-pending')
    assert proposal['digest']==digest(r.svc.get('interpretation','IN-pending','tok-cos')['proposed'])
    assert any(q['id']=='RQ-pending' and q['task_id'] is None for q in out['requests']['items'])
    assert not r.view.read('tok-peer')['approvals']['items']



def test_owner_confirmation_crash_stays_finishing_until_promoted(tmp_path):
    from tests.partnership.synth import ref
    r=rig(tmp_path);r.flow.source('SE-finish','A requested task')
    terms=dict(lead='mc',holder='mc',outcome='A reviewed design note.',done_when='The lead accepts a reviewed draft.',
               return_window=dict(at='2026-11-05T14:00:00+00:00',timezone='America/Chicago',basis='default_0800_next_day',basis_ref=None))
    r.flow.ok(cmd('interpretation.record','interpretation','IN-finish',dict(source_event_ids=['SE-finish'],
                 correction_event_ids=[],proposed=dict(outcome='A requested task',scope='personal',recipients=['principal'],
                 continuing=True,task=terms),context_refs=[],supersedes=None)), 'tok-cos')
    r.flow.adopt('IN-finish',token='tok-principal',authority=dict(kind='owner_confirmation',ref=ref('records','owner-confirmed')))
    out=r.view.read('tok-cos')
    assert next(p for p in out['approvals']['items'] if p['id']=='IN-finish')['state']=='finishing'
    r.flow.request('RQ-finish','SE-finish','A requested task',iid='IN-finish')
    assert any(p['id']=='IN-finish' for p in r.view.read('tok-cos')['approvals']['items'])
    r.flow.promote('RQ-finish','TK-finish')
    assert not any(p['id']=='IN-finish' for p in r.view.read('tok-cos')['approvals']['items'])


def child_rig(tmp_path):
    from tests.partnership.test_carry_child_reviews import delegate
    r=rig(tmp_path);r.child='TK-syn-child1'
    delegate(r.svc,r.tid,r.child,'mc')
    return r


def subtree_row(tid,scope='personal'):
    unknown_stage=dict(state='unknown',observed_at=None,receipt_ref=None)
    return dict(id='control-stop-1',data_scope=scope,scope_kind='subtree',scope_id=tid,revision=1,
        recorded=dict(state='confirmed',observed_at=NOW.isoformat(),receipt_ref=None),
        **{k:dict(unknown_stage) for k in ('effects_blocked','worker_notified','process_stop_observed','effects_reconciled')})


@pytest.mark.parametrize('unrelated',[False,True])
def test_child_trace_ancestor_stop_exact_binding(tmp_path,unrelated):
    r=child_rig(tmp_path)
    class Observer(EmptyObserver):
        def read(self,kind,scope,query,tasks,admissions):
            assert len(tasks)==1 and tasks[0].task_id==r.child
            assert tasks[0].ancestry_complete
            assert [(a.task_id,a.data_scope) for a in tasks[0].ancestors]==[(r.tid,'personal')]
            base=super().read(kind,scope,query,tasks,admissions)
            return replace(base,records=(subtree_row('TK-other-9999' if unrelated else r.tid),)) if kind=='controls' else base
    r.view.observer=Observer();before=files(r.svc.journal.root)
    out=r.view.read('tok-cos',task_id=r.child)
    assert [t['task_id'] for t in out['tasks']['items']]==[r.child]
    assert [t['id'] for t in out['trace']['records']['items'] if t['kind']=='tasks']==[r.child]
    assert out['sources']['controls']['state']==('unknown' if unrelated else 'observed')
    assert files(r.svc.journal.root)==before


@pytest.mark.parametrize('boundary',['hidden','other_scope','missing'])
def test_child_ancestry_boundary_holds_controls_without_leak(tmp_path,boundary):
    r=child_rig(tmp_path);docs,events=r.view.journal.read()
    parent=docs['tasks/'+r.tid+'.json']
    if boundary=='hidden':parent['data_scope']='private-secret'
    elif boundary=='other_scope':parent['data_scope']='shared'
    else:del docs['tasks/'+r.tid+'.json']
    r.view.journal.read=lambda:(docs,events)
    class Observer(EmptyObserver):
        def read(self,kind,scope,query,tasks,admissions):
            assert not tasks[0].ancestry_complete and tasks[0].ancestors==()
            return super().read(kind,scope,query,tasks,admissions)
    r.view.observer=Observer();out=r.view.read('tok-cos',task_id=r.child)
    assert out['sources']['controls']['state']=='unknown'
    assert out['sources']['controls']['reason']=='ancestry_unavailable'
    assert 'private-secret' not in json.dumps(out)
    assert [t['task_id'] for t in out['tasks']['items']]==[r.child]


@pytest.mark.parametrize('case',['self','cycle','overflow','limit'])
def test_ancestry_traversal_bounded_and_cycles_refused(case):
    def task(n,parent):return dict(task_id=f'TK-chain-{n:04}',data_scope='personal',environment='dev',revision=1,fence_generation=0,parent_ref=parent)
    count=34 if case=='overflow' else 33
    docs={f'tasks/TK-chain-{i:04}.json':task(i,None if i==count-1 else f'TK-chain-{i+1:04}') for i in range(count)}
    if case=='self':docs['tasks/TK-chain-0000.json']['parent_ref']='TK-chain-0000'
    if case=='cycle':docs['tasks/TK-chain-0002.json']['parent_ref']='TK-chain-0000'
    tasks={'TK-chain-0000':docs['tasks/TK-chain-0000.json']}
    if case=='limit':
        ancestors,complete=AgentWorkView._ancestry(docs,tasks)['TK-chain-0000']
        assert complete and len(ancestors)==32
    else:
        with pytest.raises(Unavailable,match='ancestry_invalid'):AgentWorkView._ancestry(docs,tasks)


def test_parent_change_during_child_observation_invalidates_snapshot(tmp_path):
    from tests.partnership.synth import ref
    r=child_rig(tmp_path)
    class Observer(EmptyObserver):
        changed=False
        def read(self,*args):
            if not self.changed:
                self.changed=True
                assert r.flow.transition(r.tid,'working',evidence=[ref('harness','parent-pickup')])['outcome']=='accepted'
            return super().read(*args)
    r.view.observer=Observer()
    with pytest.raises(Changed):r.view.read('tok-cos',task_id=r.child)
