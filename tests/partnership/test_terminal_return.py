"""Disposable journal and canonical CoS history, no provider or publication service."""
from dataclasses import replace
from types import SimpleNamespace
import pytest

from core.canonical_json import digest
from core.lead_wake.inbox import Inbox, StaleWake, Conflict
from core.lead_wake.publication import Publication
from core.lead_wake.hosts import CoSHost
from core.lead_wake.lane import Lane
from domains.cos.history import History
from services.partnership_tasks.auth import token_sha256
from services.partnership_tasks.outbox import drain_once, DestinationUnreachable
from tests.partnership.synth import service, Flow, cmd as synthetic_cmd, ref
from tests.partnership import synth

def cmd(*args, **kwargs):
    kwargs['environment']='dev'
    return synthetic_cmd(*args, **kwargs)

@pytest.fixture(autouse=True)
def dev_commands(monkeypatch):
    monkeypatch.setattr(synth, 'cmd', cmd)
from tests.cos.test_history import send


def setup(tmp_path, lead='cos', canonical=True, source_token='tok-platform', receivers=('mc','cos')):
    svc=service(tmp_path/'tasks',environment='dev',terminal_returns=receivers); flow=Flow(svc)
    history=History(tmp_path/'history','dev')
    cid=history.create('Synthetic task')['conversation_id'];tid='t-000000000001'
    history.begin(send(cid,tid));history.answer(cid,tid,'Work recorded.')
    source={'store':{'mc':'mc-floor','cos':'cos-history'}[lead] if canonical else 'records',
            'id':cid+':'+tid,'position':1}
    flow.ok(cmd('source_event.record','source_event','SE-terminal',
                dict(source=source,content='Synthetic request.',correction_of=None)),source_token)
    flow.interpret('IN-terminal',['SE-terminal'],'Synthetic result.')
    flow.adopt('IN-terminal');flow.request('RQ-terminal','SE-terminal','Synthetic request.',iid='IN-terminal')
    flow.promote('RQ-terminal','TK-terminal',lead=lead,holder=lead)
    allowed=[True];settled=[True]
    host=CoSHost(history=history,lane=Lane(tmp_path/'lane',environment='dev',lead='cos'),
                 principal='principal',environment='dev',access=lambda _:allowed[0],settled=lambda _:settled[0])
    reader=SimpleNamespace(get=lambda kind,key:svc.get(kind,key,'tok-cos'))
    inbox=Inbox(tmp_path/'inbox.sqlite',lambda _:None)
    dest=Publication(journal=inbox,reader=reader,host=host,principal='principal',lead=lead,environment='dev')
    return SimpleNamespace(svc=svc,flow=flow,history=history,cid=cid,source=source,allowed=allowed,
                           settled=settled,dest=dest,inbox=inbox,lead=lead)


def terminal(r,state='failed'):
    if state=='completed':
        r.flow.transition('TK-terminal','working',token='tok-'+r.lead,evidence=[ref('harness','start')])
        d=r.flow.ready_for_acceptance('TK-terminal',author='tok-'+r.lead,reviewer='tok-'+('mc' if r.lead=='cos' else 'cos'))
        result=r.flow.accept('TK-terminal',d,token='tok-'+r.lead)
    else:
        result=r.flow.transition('TK-terminal',state,token='tok-'+r.lead,
                                 reason='Worker-controlled text MUST NOT BE RETURNED',evidence=[ref('harness','uncertain')])
    assert result['outcome']=='accepted',result
    return rows(r)


def rows(r):
    return r.svc.journal.view(lambda:[r.svc.journal.read('outbox/'+p.name)
        for p in (r.svc.journal.root/'outbox').glob('*.json')
        if r.svc.journal.read('outbox/'+p.name)['destination']=='lead_publication'])


def drain(r,row):
    return drain_once(r.svc,'tok-drainer',None,row['operation_id'],publication=r.dest)


@pytest.mark.parametrize('lead',['mc','cos'])
@pytest.mark.parametrize('state',['failed','canceled','rejected','completed'])
def test_terminal_intent_atomic_exact_original_source_no_artifacts(tmp_path,lead,state):
    r=setup(tmp_path,lead); out=terminal(r,state)
    assert len(out)==1
    p=out[0]['packet'];task=r.svc.get('task','TK-terminal','tok-principal')
    assert p['source_ref']==r.source and p['lead']==lead
    assert p['status']['revision']==task['revision'] and p['status']['state']==state
    assert p['result_digest']==digest(p['status']) and out[0]['bundle_digest']==digest(p)
    assert 'review' not in p and 'artifacts' not in p and 'Worker-controlled' not in p['text']
    assert 'uncertain' in p['text'] and 'does not confirm they stopped' in p['text']
    assert drain_once(r.svc,'tok-drainer',None,out[0]['operation_id'])=='pending'


def test_noncanonical_source_cannot_choose_return_destination(tmp_path):
    r=setup(tmp_path,canonical=False)
    assert terminal(r)==[]


def test_real_cos_delivery_duplicate_readback_and_no_model_review(tmp_path):
    r=setup(tmp_path);row=terminal(r)[0]
    assert drain(r,row)=='acknowledged'
    current=r.svc.get('outbox',row['operation_id'],'tok-cos')
    receipt=r.dest.deliver(row['operation_id'],row['bundle_digest'],task_id='TK-terminal',kind='task_terminal_status',attempt=1)
    assert r.dest.lookup(row['operation_id'],attempt=1)==dict(state='applied',**receipt)
    assert len(r.history.turns(r.cid)['notes'])==1
    assert r.svc.get('task','TK-terminal','tok-cos')['reviews']==[]
    with r.inbox._db() as db:
        assert db.execute('SELECT count(*) FROM reviews').fetchone()[0]==0


def test_lost_result_reconciles_without_second_send(tmp_path):
    r=setup(tmp_path);row=terminal(r)[0];original=r.dest.deliver;calls=[]
    def lose(*a,**k):
        calls.append(1);original(*a,**k);raise DestinationUnreachable()
    r.dest.deliver=lose
    assert drain(r,row)=='unknown'
    assert drain(r,row)=='acknowledged'
    assert len(calls)==1 and len(r.history.turns(r.cid)['notes'])==1


@pytest.mark.parametrize('gate',['access','disconnected','binding','private'])
def test_current_disclosure_and_disconnected_recipient_never_ack(tmp_path,gate):
    r=setup(tmp_path);row=terminal(r)[0]
    if gate=='access':r.allowed[0]=False
    elif gate=='disconnected':r.settled[0]=False
    elif gate=='binding':
        key=token_sha256('tok-cos');r.svc.bindings._by_hash[key]=replace(r.svc.bindings._by_hash[key],revoked_at=r.svc._clock())
    else:
        from core import durable_files as fsio
        c=r.history.conversation(r.cid);c['private']=True;fsio.write_doc(r.history._conversation_path(r.cid),c)
    with pytest.raises((PermissionError,RuntimeError,StaleWake,ValueError)):drain(r,row)
    assert not r.history.turns(r.cid)['notes']
    assert r.svc.get('outbox',row['operation_id'],'tok-principal')['state']=='attempted'


def test_absent_attempt_fences_delayed_delivery(tmp_path):
    r=setup(tmp_path);row=terminal(r)[0]
    from services.partnership_tasks.outbox import _cmd,RUNTIME
    c=_cmd(row,'attempted',environment='dev',runtime=RUNTIME)
    assert r.svc.submit(c,'tok-drainer')['outcome']=='accepted'
    assert r.dest.lookup(row['operation_id'],attempt=1)=={'state':'absent'}
    with pytest.raises(StaleWake):
        r.dest.deliver(row['operation_id'],row['bundle_digest'],task_id='TK-terminal',kind='task_terminal_status',attempt=1)
    assert not r.history.turns(r.cid)['notes']


@pytest.mark.parametrize('change',['text','source','bool','extra'])
def test_exact_status_binding_refuses_substitution(tmp_path,change):
    from services.partnership_tasks.terminal_return import valid
    r=setup(tmp_path);row=terminal(r)[0];p=row['packet']
    assert valid(p,row['operation_id'])
    if change=='text':p['text']='Approved artifact'
    elif change=='source':p['source_ref']['id']='other:turn'
    elif change=='bool':p['status']['revision']=True
    else:p['review']={'verdict':'approve'}
    assert not valid(p,row['operation_id'])


def test_reopen_preserves_historical_status_and_new_episode_is_distinct(tmp_path):
    r=setup(tmp_path);first=terminal(r)[0]
    t=r.svc.get('task','TK-terminal','tok-principal')
    r.flow.ok(cmd('task.reopen','task','TK-terminal',{'reason':'new attempt'},expected=t['revision']),'tok-cos')
    assert drain(r,first)=='acknowledged'
    all_rows=terminal(r)
    assert len(all_rows)==2 and len({x['operation_id'] for x in all_rows})==2
    assert any(x['packet']==first['packet'] for x in all_rows)


def test_correction_cancel_and_child_cascade_owe_atomic_status(tmp_path):
    r=setup(tmp_path)
    t=r.svc.get('task','TK-terminal','tok-principal')
    r.flow.ok(cmd('task.delegate','task','TK-terminal',dict(child_task_id='TK-child',holder='worker-a',
        outcome='Synthetic child',done_when='Lead accepts',return_window=None,fence_generation=t['fence_generation']),
        expected=t['revision']),'tok-cos')
    r.flow.source('SE-cancel','Cancel that.',correction_of='SE-terminal')
    rq=r.svc.get('request','RQ-terminal','tok-principal')
    c=cmd('correction.apply','request','RQ-terminal',dict(correction_event_id='SE-cancel',changes=['cancel'],
        interpretation_ref=None,intent_text=None),expected=rq['revision'])
    assert r.svc.submit(c,'tok-principal')['outcome']=='accepted'
    assert r.svc.submit(c,'tok-principal')['replayed']
    out=rows(r)
    assert {x['task_id'] for x in out}=={'TK-terminal','TK-child'}
    assert all(x['packet']['status']['state']=='canceled' and x['packet']['source_ref']==r.source for x in out)
    assert all(drain(r,x)=='acknowledged' for x in out)
    assert len(r.history.turns(r.cid)['notes'])==2


def test_reassigned_lead_returns_to_original_canonical_conversation(tmp_path):
    r=setup(tmp_path)
    t=r.svc.get('task','TK-terminal','tok-principal')
    r.flow.ok(cmd('task.assign','task','TK-terminal',dict(role='lead',seat='mc',reason='handoff'),
                  expected=t['revision']),'tok-principal')
    row=terminal(r)[0]  # original CoS holder may report failure
    assert row['packet']['lead']=='cos' and row['packet']['source_ref']==r.source
    assert drain(r,row)=='acknowledged'


def test_two_terminal_commands_race_only_one_journal_intent(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    r=setup(tmp_path)
    t=r.svc.get('task','TK-terminal','tok-principal')
    def command(state):
        return cmd('task.transition','task','TK-terminal',dict(to=state,reason='end',waiting=None,
                    evidence_refs=[ref('harness','unknown')],fence_generation=t['fence_generation']),expected=t['revision'])
    with ThreadPoolExecutor(max_workers=2) as pool:
        calls=[pool.submit(r.svc.submit,command(state),'tok-cos') for state in ('failed','canceled')]
        results=[f.result() for f in calls]
    assert sum(x['outcome']=='accepted' for x in results)==1
    assert len(rows(r))==1


def test_platform_shaped_source_from_agent_is_not_return_authority(tmp_path):
    r=setup(tmp_path,source_token='tok-cos')
    assert terminal(r)==[]


def test_publication_namespace_is_not_caller_owned(tmp_path):
    r=setup(tmp_path);t=r.svc.get('task','TK-terminal','tok-principal')
    result=r.svc.submit(cmd('task.request_admission','task','TK-terminal',dict(
        operation_id='OB-publish-'+'a'*40,bundle_digest='sha256:'+'a'*64,
        bundle_ref=ref('artifacts','bundle'),fence_generation=t['fence_generation']),expected=t['revision']),'tok-cos')
    assert result['outcome']=='refused' and result['detail']=='reserved_operation_id'


def test_journal_recovers_terminal_and_return_together(tmp_path,monkeypatch):
    from core import durable_files as fsio
    from services.partnership_tasks.service import TaskService
    r=setup(tmp_path);t=r.svc.get('task','TK-terminal','tok-principal')
    c=cmd('task.transition','task','TK-terminal',dict(to='failed',reason='failure',waiting=None,
        evidence_refs=[ref('harness','uncertain')],fence_generation=t['fence_generation']),expected=t['revision'])
    real=fsio.write_doc
    def crash(path,record):
        if record.get('operation')=='publish_return':raise OSError('synthetic crash')
        return real(path,record)
    with monkeypatch.context() as m:
        m.setattr(fsio,'write_doc',crash)
        assert r.svc.submit(c,'tok-cos')['code']=='store_unavailable'
    peer=TaskService(r.svc.journal.root,'dev',r.svc.bindings,clock=r.svc._clock)
    assert peer.submit(c,'tok-cos')['replayed']
    assert len(rows(r))==1 and peer.get('task','TK-terminal','tok-cos')['state']=='failed'


def test_duplicate_drainers_cannot_create_two_canonical_notes(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    r=setup(tmp_path);row=terminal(r)[0]
    reached,release=Event(),Event();original=r.dest.deliver
    def delayed(*args,**kwargs):
        reached.set()
        assert release.wait(3)
        return original(*args,**kwargs)
    r.dest.deliver=delayed
    with ThreadPoolExecutor(max_workers=1) as pool:
        first=pool.submit(drain,r,row)
        assert reached.wait(3)
        # Another drainer proves absence while the admitted sender is delayed.
        assert drain(r,row)=='pending'
        release.set()
        with pytest.raises(StaleWake):first.result(timeout=3)
    assert not r.history.turns(r.cid)['notes']
    r.dest.deliver=original
    assert drain(r,row)=='acknowledged'
    assert len(r.history.turns(r.cid)['notes'])==1


def test_wrong_principal_cannot_disclose_status(tmp_path):
    r=setup(tmp_path);row=terminal(r)[0]
    r.dest.principal='different-owner'
    with pytest.raises(Conflict):drain(r,row)
    assert not r.history.turns(r.cid)['notes']


def test_binding_revoked_while_waiting_for_conversation_lane(tmp_path):
    from contextlib import contextmanager
    r=setup(tmp_path);row=terminal(r)[0];original=r.dest.host.lane
    @contextmanager
    def lane(*args):
        with original(*args) as admitted:
            key=token_sha256('tok-cos')
            r.svc.bindings._by_hash[key]=replace(r.svc.bindings._by_hash[key],revoked_at=r.svc._clock())
            yield admitted
    r.dest.host.lane=lane
    with pytest.raises((PermissionError,StaleWake)):drain(r,row)
    assert not r.history.turns(r.cid)['notes']


def test_conflicting_legacy_publication_id_fails_with_fixed_refusal(tmp_path,monkeypatch):
    r=setup(tmp_path);original=r.svc.journal.read
    def read(path):
        if path.startswith('outbox/OB-publish-'):
            return {'operation':'admit_bundle','destination':'harness'}
        return original(path)
    with monkeypatch.context() as m:
        m.setattr(r.svc.journal,'read',read)
        result=r.flow.transition('TK-terminal','failed',token='tok-cos',reason='failed',evidence=[ref('harness','unknown')])
    assert result['outcome']=='refused' and result['detail']=='terminal_return_identity_conflict'
    assert r.svc.get('task','TK-terminal','tok-principal')['state']=='submitted'
    assert rows(r)==[]


@pytest.mark.parametrize('outcome',['failed','refused','timed_out','cancelled','output_limit','interrupted','expired'])
def test_existing_runner_terminal_outcomes_owe_status_once(tmp_path,outcome):
    from services.partnership_tasks.runner_door import RunnerDoor
    r=setup(tmp_path)
    reader=SimpleNamespace(get=lambda kind,key:r.svc.get(kind,key,'tok-cos'))
    client=SimpleNamespace(submit=lambda command:r.svc.submit(command,'tok-cos'))
    door=RunnerDoor(lambda:pytest.fail('no database needed for supplied synthetic outcome'),principal='principal',
        environment='dev',reader=reader,seats={'cos':client},task_environment='dev')
    item=dict(state=outcome,step='build',request_id='synthetic-terminal-item',generation=1)
    op=dict(task_id='TK-terminal',fence=0,_items=[item])
    assert door.settle(op,{})[-1]==('task.transition:failed','TK-terminal','accepted')
    out=rows(r)
    assert len(out)==1 and out[0]['packet']['status']['state']=='failed'
    assert door.settle(op,{})==[]
    assert drain(r,out[0])=='acknowledged'


def test_unconfirmed_runner_is_not_fabricated_terminal_status(tmp_path):
    from services.partnership_tasks.runner_door import RunnerDoor
    r=setup(tmp_path)
    door=RunnerDoor(None,principal='principal',environment='dev',task_environment='dev',seats={},
        reader=SimpleNamespace(get=lambda kind,key:r.svc.get(kind,key,'tok-cos')))
    assert door.settle(dict(task_id='TK-terminal',fence=0,_items=[dict(state='unknown')]),{})==[]
    assert rows(r)==[]


# Staging, 7 Dec 2026: no receiver was set up, and every ended task still queued a message nobody could take.

@pytest.mark.parametrize('lead',['mc','cos'])
@pytest.mark.parametrize('state',['failed','canceled','rejected','completed'])
def test_no_message_is_queued_for_a_lead_without_a_receiver(tmp_path,lead,state):
    other={'mc':'cos','cos':'mc'}[lead]
    r=setup(tmp_path,lead,receivers=(other,))
    assert terminal(r,state)==[]
    assert r.svc.get('task','TK-terminal','tok-principal')['state']==state


def test_a_service_started_without_the_setting_has_no_receivers(tmp_path):
    from services.partnership_tasks.service import TaskService
    r=setup(tmp_path)
    assert TaskService(tmp_path/'plain','dev',r.svc.bindings).terminal_returns==frozenset()
    with pytest.raises(ValueError):
        TaskService(tmp_path/'bad','dev',r.svc.bindings,terminal_returns=('codex',))


def test_the_end_message_itself_is_not_an_unresolved_effect_until_it_was_sent(tmp_path):
    r=setup(tmp_path);t=r.svc.get('task','TK-terminal','tok-principal')
    c=cmd('task.transition','task','TK-terminal',dict(to='canceled',reason='not needed',waiting=None,
        evidence_refs=[ref('harness','end')],fence_generation=t['fence_generation']),expected=t['revision'])
    result=r.svc.submit(c,'tok-cos')
    assert result['outcome']=='accepted' and result['open_effects']==[]
    row=rows(r)[0]                                  # queued before the fix, or with a receiver: it waits, unseen
    assert row['state']=='pending' and row['attempts']==[]
    from services.partnership_tasks.outbox import _cmd,RUNTIME
    assert r.svc.submit(_cmd(row,'attempted',environment='dev',runtime=RUNTIME),'tok-drainer')['outcome']=='accepted'
    assert r.svc.submit(c,'tok-cos')['open_effects']==[row['operation_id']]      # sent, answer not known: it shows
