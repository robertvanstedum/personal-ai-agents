from dataclasses import replace
import pytest
from core.lead_wake.lane import Lane
from tests.partnership.test_lead_return_publication import rig,send
from core.lead_wake.planning_wait import PlanningWait, Request


def test_cos_real_admission_and_recovery(tmp_path):
    r=rig(tmp_path)
    lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    host=r.dest.host
    host.execution_lane=lane
    a=r.p['conversation_id']
    b=r.history.create('Independent')['conversation_id']
    req=Request('robert','dev','cos',a,r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'a'*64)
    def open_wait():
        return PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(
            repository_commit='b'*40,revision=req.revision,document=req.document,
            initiative_id=req.initiative,content='sample'))
    wait=open_wait()
    wait.register(req)
    def answer(tid):
        with lane.hold(blocking=False,conversation_id=b) as held:
            assert held
            r.history.begin(send(b,tid))
            r.history.answer(b,tid,'Saved in B')
    answer('t-000000000002')
    assert wait.observe(req)
    calls=[]
    def run(request,sha,admission):
        calls.append((request,sha))
        answer('t-000000000003')
        raise ConnectionError('lost confirmation')
    for field in ('principal','task_id','conversation_id','lead','environment','source_ref'):
        with pytest.raises(PermissionError):
            wait._with_admission(req,host,lambda _:dict(r.p,**{field:'different'}),run)
    with lane.hold(blocking=False,conversation_id=a) as held:
        assert held and not wait._with_admission(req,host,lambda _:r.p,run)
    assert wait.status(req)=='ready'
    with pytest.raises(ConnectionError):
        wait._with_admission(req,host,lambda _:r.p,run)
    saved=r.history.turns(b)['items']
    assert [t['turn_id'] for t in saved]==['t-000000000002','t-000000000003']
    assert all(t['status']=='answered' and t['reply_text']=='Saved in B' for t in saved)
    assert open_wait().register(req)=='completion_unknown'
    assert not open_wait()._with_admission(req,host,lambda _:r.p,run)
    assert calls==[(req,'b'*40)]
    wait.cancel(req)
    assert open_wait().status(req)=='cancelled_after_claim'
    r.allowed[0]=False
    with pytest.raises(PermissionError):
        open_wait().status(req)


def test_revoke_after_claim_is_known_unsent_and_corrupt_row_isolated(tmp_path,monkeypatch,caplog):
    r=rig(tmp_path)
    host=r.dest.host
    host.execution_lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    req=Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'a'*64)
    wait=PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(
        repository_commit='b'*40,revision=req.revision,document=req.document,
        initiative_id=req.initiative,content='sample'))
    broken=replace(req,request='broken')
    wait.register(broken)
    wait.register(req)
    with r.inbox._db() as db:
        db.execute("UPDATE planning_waits SET request_json=? WHERE id=?",('private-unreadable',broken.identity))
    assert list(wait.recover('robert','dev','cos'))==[(req,'waiting')]
    assert 'damaged planning wait' in caplog.text and 'private-unreadable' not in caplog.text
    assert wait.observe(req)
    original=wait._take
    def revoke(*args):
        assert original(*args)
        r.allowed[0]=False
        return True
    monkeypatch.setattr(wait,'_take',revoke)
    with pytest.raises(PermissionError,match='current disclosure unavailable'):
        wait._with_admission(req,host,lambda _:r.p,lambda *_:pytest.fail('work started after revocation'))
    with pytest.raises(PermissionError):
        wait.cancel(req)
    r.allowed[0]=True
    assert wait.status(req)=='ready'
    monkeypatch.setattr(wait,'_take',original)
    with pytest.raises(PermissionError):
        wait._with_admission(req,host,lambda _:{k:v for k,v in r.p.items() if k!='principal'},lambda *_:None)
    assert wait.status(req)=='ready'


def test_cos_reconcile_after_saved_reply_and_lost_ack(tmp_path):
    r=rig(tmp_path)
    host=r.dest.host
    host.execution_lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    req=Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'e'*64)
    def restart():
        return PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(
            repository_commit='b'*40,revision=req.revision,document=req.document,
            initiative_id=req.initiative,content='sample'))
    wait=restart()
    packet=dict(r.p,id='consult:'+wait.publication_id(req,'b'*40))
    wait.register(req)
    assert wait.observe(req)
    def publish(*_):
        host.write(packet)
        raise ConnectionError('ack lost after durable write')
    with pytest.raises(ConnectionError):
        wait._with_admission(req,host,lambda _:packet,publish)
    assert restart().status(req)=='completion_unknown'
    assert not restart().reconcile(req,host,lambda _:None)
    assert not restart().reconcile(req,host,lambda _:dict(packet,id='consult:wrong'))
    r.allowed[0]=False
    with pytest.raises(PermissionError):
        restart().reconcile(req,host,lambda _:packet)
    r.allowed[0]=True
    assert restart().reconcile(req,host,lambda _:packet)
    assert restart().status(req)=='saved'
    assert not restart()._with_admission(req,host,lambda _:packet,publish)
    assert len(r.history.turns(req.conversation)['notes'])==1


def test_cos_late_bound_publication_and_restart(tmp_path):
    from core import durable_files
    r=rig(tmp_path)
    host=r.dest.host
    host.execution_lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    req=Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'f'*64)
    doc=dict(repository_commit='a'*40,revision=req.revision,document=req.document,
             initiative_id=req.initiative,content='sample')
    def restart():
        return PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(doc))
    source={key:r.p[key] for key in ('lead','principal','environment','data_scope',
                                      'task_id','conversation_id','source_ref')}
    result=tmp_path/'outbox.json'
    calls=[]
    def produce(request,sha,held):
        held.check()
        calls.append(request)
        op=PlanningWait.publication_id(request,sha)
        durable_files.write_doc(result,dict(source,id='consult:'+op,text='Generated during review',
                                             created_at=r.p['created_at']))
    def resolve(op):
        packet=durable_files.read_doc(result)
        return packet if packet and packet['id']=='consult:'+op else None
    wait=restart()
    wait.register(req)
    assert wait.observe(req)
    assert 'text' not in source and not result.exists()
    assert wait._with_admission(req,host,lambda _:source,produce)
    assert restart().status(req)=='completion_unknown'
    assert not restart().publish_saved(req,host,lambda _:None)
    doc['revision']='sha256:'+'b'*64
    assert not restart().publish_saved(req,host,resolve)
    doc['revision']=req.revision
    with host.execution_lane.hold(blocking=False,conversation_id=req.conversation) as busy:
        assert busy and not restart().publish_saved(req,host,resolve)
    assert not r.history.turns(req.conversation)['notes']
    assert restart().publish_saved(req,host,resolve)
    assert restart().status(req)=='saved'
    assert not restart().publish_saved(req,host,resolve)
    assert not restart()._with_admission(req,host,lambda _:source,produce)
    assert calls==[req] and len(r.history.turns(req.conversation)['notes'])==1


@pytest.mark.parametrize('order',['stop_first','write_first','lost_ack'])
def test_stop_serializes_with_saved_note_and_recovery(tmp_path,order,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    r=rig(tmp_path)
    host=r.dest.host
    host.execution_lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    req=Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'f'*64)
    def restart():
        return PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(
            repository_commit='b'*40,revision=req.revision,document=req.document,
            initiative_id=req.initiative,content='sample'))
    wait=restart()
    packet=dict(r.p,id='consult:'+wait.publication_id(req,'b'*40))
    wait.register(req)
    assert wait.observe(req)
    assert wait._with_admission(req,host,lambda _:r.p,lambda *_:None)
    def unknown():
        return list(restart().recover(req.principal,req.environment,req.lead,unresolved=True))
    assert unknown()==[(req,'completion_unknown')]
    assert not list(restart().recover('other',req.environment,req.lead,unresolved=True))
    assert not list(restart().recover(req.principal,req.environment,req.lead))
    resolve=lambda _:packet
    if order=='stop_first':
        wait.cancel(req)
        assert not restart().publish_saved(req,host,resolve)
        assert not restart().reconcile(req,host,resolve)
        assert unknown()==[(req,'cancelled_after_claim')]
        assert not r.history.turns(req.conversation)['notes']
        return
    entered,release=Event(),Event()
    write=host.write
    def append(p):
        entered.set()
        assert release.wait(5)
        write(p)
        if order=='lost_ack':
            raise ConnectionError('crashed before receipt')
    monkeypatch.setattr(host,'write',append)
    with ThreadPoolExecutor(2) as pool:
        pub=pool.submit(wait.publish_saved,req,host,resolve)
        assert entered.wait(5)
        stop=pool.submit(restart().cancel,req)
        release.set()
        if order=='lost_ack':
            with pytest.raises(ConnectionError):
                pub.result()
        else:
            assert pub.result()
        stop.result()
    if order=='lost_ack':
        assert unknown()==[(req,'cancelled_after_claim')]
        assert restart().reconcile(req,host,resolve)
    assert restart().status(req)=='saved'
    assert not unknown()
    assert len(r.history.turns(req.conversation)['notes'])==1
