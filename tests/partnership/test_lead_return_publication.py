from types import SimpleNamespace
from contextlib import contextmanager
import pytest
from flask import Flask
from core.canonical_json import digest
from services.partnership_tasks.helper_return import displayed_text
from core.lead_wake.publication import Publication
from core.lead_wake.inbox import Inbox,StaleWake
from core.lead_wake.hosts import CoSHost
from core.lead_wake.lane import Lane
from core.lead_wake.transport import blueprint,Port
from domains.cos.history import History
from tests.cos.test_history import send


def rig(tmp_path):
    history=History(tmp_path/'history','dev')
    cid=history.create('Return test')['conversation_id']
    tid='t-000000000001'
    history.begin(send(cid,tid));history.answer(cid,tid,'I asked the EA.')
    source={'store':'cos-history','id':cid+':'+tid,'position':1}
    wake='OB-wake-'+'a'*40
    op='OB-publish-'+'a'*40
    review={'verdict':'approve','reasons':'Checked source','answer':'EA found the reminder.'}
    packet=dict(kind='helper_return_committed',wake_operation_id=wake,task_id='TK-test',lead='cos',principal='robert',environment='dev',data_scope='personal',source_event_id='SE-owner',source_ref=source,conversation_id=cid,source_turn_id=tid,store='cos-history',id='consult:'+op,created_at='2026-11-11T01:00:00+00:00',result_digest='sha256:'+'b'*64,review=review,review_digest=digest(review),drafted_by='ea',text=displayed_text('cos','ea',review['answer']))
    row=dict(operation_id=op,operation='publish_return',destination='lead_publication',packet=packet,bundle_digest=digest(packet),task_id='TK-test',state='attempted',attempts=[{'observation':'attempted'}])
    reader=SimpleNamespace(get=lambda kind,key:row if kind=='outbox' else dict(source=source,data_scope='personal',provenance={'origin':'platform'}))
    inbox=Inbox(tmp_path/'inbox.sqlite',lambda _:dict(lead='cos',result_digest=packet['result_digest']))
    with inbox._db() as db:
        import json
        db.execute('INSERT INTO entries VALUES(?,?,?,?)',(wake,'x',json.dumps(dict(lead='cos',result_digest=packet['result_digest'])),'reviewed'))
    allowed=[True];settled=[True]
    host=CoSHost(history=history,lane=Lane(tmp_path/'lanes',environment='dev',lead='cos'),principal='robert',environment='dev',access=lambda _:allowed[0],settled=lambda _:settled[0])
    dest=Publication(journal=inbox,reader=reader,host=host,principal='robert',lead='cos',environment='dev')
    return SimpleNamespace(dest=dest,row=row,p=packet,op=op,inbox=inbox,history=history,allowed=allowed,settled=settled)


def deliver(r):return r.dest.deliver(r.op,r.row['bundle_digest'],task_id='TK-test',kind='helper_return_committed',attempt=1)


def test_real_cos_history_readback_retry_and_lost_ack(tmp_path):
    r=rig(tmp_path)
    first=deliver(r)
    assert deliver(r)==first
    assert r.dest.lookup(r.op,attempt=1)==dict(state='applied',**first)
    assert len(r.history.turns(r.p['conversation_id'])['notes'])==1
    assert r.inbox.status(r.p['wake_operation_id'])=='presented'


def test_absence_fences_delayed_attempt_and_pending_not_deliverable(tmp_path):
    r=rig(tmp_path)
    assert r.dest.lookup(r.op,attempt=1)=={'state':'absent'}
    with pytest.raises(StaleWake):deliver(r)
    r.row['state']='pending'
    with pytest.raises(StaleWake):r.dest.lookup(r.op,attempt=2)
    assert not r.history.turns(r.p['conversation_id'])['notes']


@pytest.mark.parametrize('gate',['access','settled','private','pending'])
def test_disclosure_and_owner_priority_gates(tmp_path,gate):
    r=rig(tmp_path)
    if gate=='access':r.allowed[0]=False
    if gate=='settled':r.settled[0]=False
    if gate=='private':
        from core import durable_files as fsio
        c=r.history.conversation(r.p['conversation_id']);c['private']=True
        fsio.write_doc(r.history._conversation_path(c['conversation_id']),c)
    if gate=='pending':r.history.begin(send(r.p['conversation_id'],'t-000000000002'))
    with pytest.raises((PermissionError,RuntimeError)):deliver(r)
    assert not r.history.turns(r.p['conversation_id'])['notes']


def test_endpoint_authentication_and_no_model_selected_text(tmp_path):
    r=rig(tmp_path);app=Flask(__name__)
    app.register_blueprint(blueprint(token='secret',inbox=r.inbox,publication=r.dest))
    c=app.test_client();path='/internal/lead-return/v1/publication/deliver'
    body=dict(operation_id=r.op,payload_digest=r.row['bundle_digest'],task_id='TK-test',kind='helper_return_committed',attempt=1)
    assert c.post(path,json=body).status_code==401
    assert c.post(path,json=dict(body,text='injected'),headers={'Authorization':'Bearer secret'}).status_code==400
    assert c.post(path,json=body,headers={'Authorization':'Bearer secret'}).status_code==200


def test_cos_inline_reads_only_saved_answer_and_current_access(tmp_path):
    r=rig(tmp_path)
    host=r.dest.host
    candidate=dict(r.p)
    answer=host.inline_answer(candidate)
    assert answer==(r.p['source_ref']['id'],'I asked the EA.')
    r.allowed[0]=False
    with pytest.raises(PermissionError):host.inline_answer(candidate)


def test_access_only_credential_cannot_deliver_or_lookup(tmp_path):
    r=rig(tmp_path);app=Flask(__name__)
    app.register_blueprint(blueprint(token='delivery-only',access_token='access-only',
        inbox=r.inbox,publication=r.dest,access=lambda:r.allowed[0]))
    c=app.test_client();base='/internal/lead-return/v1'
    access={'Authorization':'Bearer access-only'}
    delivery={'Authorization':'Bearer delivery-only'}
    assert c.post(base+'/access/check',json={},headers=access).json=={'active':True}
    r.allowed[0]=False
    assert c.post(base+'/access/check',json={},headers=access).json=={'active':False}
    assert c.post(base+'/access/check',json={},headers=delivery).status_code==401
    for channel in ('wake','publication'):
        for action in ('deliver','lookup'):
            assert c.post(base+'/'+channel+'/'+action,json={},headers=access).status_code==401


def test_access_endpoint_without_dedicated_credential_refuses(tmp_path):
    r=rig(tmp_path);app=Flask(__name__)
    app.register_blueprint(blueprint(token='delivery-only',inbox=r.inbox,publication=r.dest,access=lambda:True))
    assert app.test_client().post('/internal/lead-return/v1/access/check',json={},
        headers={'Authorization':'Bearer delivery-only'}).status_code==401


def test_cos_inline_stop_and_pending_never_prove_presentation(tmp_path):
    r=rig(tmp_path)
    cid=r.p['conversation_id'];tid='t-000000000002'
    r.history.begin(send(cid,tid))
    c=dict(r.p,source_ref={'store':'cos-history','id':cid+':'+tid})
    with pytest.raises(RuntimeError):r.dest.host.inline_answer(c)
    r.history.stop(cid,tid,lambda:None)
    assert r.dest.host.inline_answer(c) is None


def test_split_cos_saved_answers_during_wait_and_review(tmp_path):
    r = rig(tmp_path)
    lane = Lane(tmp_path / "lanes", environment="dev", lead="cos", split=True)
    r.dest.host.execution_lane = lane
    a = r.p["conversation_id"]
    b = r.history.create("Independent conversation")["conversation_id"]

    def answer_b(tid):
        with lane.hold(blocking=False, conversation_id=b) as acquired:
            assert acquired
            r.history.begin(send(b, tid))
            r.history.answer(b, tid, "Saved in B")
            saved = r.history.turns(b)["items"][-1]
            assert saved["turn_id"] == tid and saved["status"] == "answered"
            assert saved["reply_text"] == "Saved in B"

    answer_b("t-000000000002")
    with r.dest.host.lane(r.op, r.p) as held:
        assert held
        with lane.hold(blocking=False, conversation_id=a) as same:
            assert not same
        answer_b("t-000000000003")
        assert not r.dest.host.read(r.p)
        r.dest.host.write(r.p)
        assert r.dest.host.read(r.p)
    assert deliver(r) == deliver(r)
    assert len(r.history.turns(a)["notes"]) == 1
    assert not r.history.turns(b)["notes"]
    assert r.inbox.status(r.p["wake_operation_id"]) == "presented"


@pytest.mark.parametrize("same", [True, False])
def test_split_cos_respects_pending_in_source_conversation(tmp_path, same):
    r = rig(tmp_path)
    r.dest.host.execution_lane = Lane(tmp_path / "lanes", environment="dev", lead="cos", split=True)
    cid = r.p["conversation_id"] if same else r.history.create("Independent")["conversation_id"]
    r.history.begin(send(cid, "t-000000000002"))
    if same:
        with pytest.raises(RuntimeError, match="conversation busy"):
            deliver(r)
    else:
        assert deliver(r)["receipt"]["id"] == r.op


def test_split_publication_requires_matching_live_slot(tmp_path):
    from contextvars import copy_context
    r = rig(tmp_path)
    host = r.dest.host
    host.execution_lane = Lane(tmp_path / "lanes", environment="dev", lead="cos", split=True)
    with pytest.raises(RuntimeError, match="bound publication"):
        host.write(r.p)
    with host.lane(r.op, r.p) as held:
        assert held
        stale = copy_context()
        with pytest.raises(RuntimeError, match="bound publication"):
            host.write(dict(r.p, text="different reply"))
        r.allowed[0] = False
        with pytest.raises(PermissionError):
            host.write(r.p)
    r.allowed[0] = True
    with pytest.raises(RuntimeError, match="expired"):
        stale.run(host.write, r.p)
    assert not host.read(r.p)
