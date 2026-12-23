from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import os
import pytest
from test_cos_binding import store, clock, USER, INST, RUN, NotBound
from turn_outputs import Outputs
from bound_outputs import begin, download


@pytest.fixture
def outputs(tmp_path):
    return Outputs(tmp_path/'synthetic.sqlite')


def turn(n):
    return f't-{n:032x}'


class StubHistory:
    from contextlib import nullcontext as _locked
    environment = "dev"

    def __init__(self,status):
        self.status = status

    def conversation(self,chat):
        return dict(environment="dev")

    def _turn_locked(self,chat,tid):
        return dict(conversation_id=chat,turn_id=tid,channel="web",status=self.status)


def headers(store, n, **changes):
    chat = 'chat-'+str(n)
    tid = turn(n)
    row = dict(principal='fixture', origin='owner',scope='owner', audience=chat,
               agent_entry='cos-agent-a', session_user=USER,lifetime_s=60,
               owner_request_id='request-'+str(n),supersession_key='owner:'+chat,
               source_ref={'conversation_id':chat,'turn_id':tid})
    assert store.record(tid, **{**row,**changes})
    assert store.attach_run(tid,RUN.format(n))
    return dict(run_id=RUN.format(n),tool_call_id='write',instance_id=INST,
                agent_id='cos-agent-a',session_user=USER)


def allow(dest):
    return dest.owner=='fixture'


def read(outputs,store,receipt,chat='chat-1',owner='fixture',permitted=allow):
    return download(outputs,store,receipt['url'].split('/')[-1],owner=owner,chat=chat,permitted=permitted,history=StubHistory("answered"))


def test_interleaved_writers(store,outputs):
    batches=[begin(outputs,store,headers(store,i),permitted=allow,history=StubHistory("pending")) for i in (1,2)]
    barrier=Barrier(2)
    def work(batch,text):
        batch.write('report.md',text)
        barrier.wait(timeout=5)
        return batch.publish()[0]
    with ThreadPoolExecutor(2) as pool:
        a,b=pool.map(work,batches,[b'typed',b'voice'])
    assert a['url']!=b['url']
    store.end(turn(1))
    store.end(turn(2))
    reopened=Outputs(outputs.path)
    assert read(reopened,store,a)==('report.md',b'typed')
    assert read(reopened,store,b,'chat-2')==('report.md',b'voice')
    for denied in [dict(chat='chat-2'),dict(owner='other'),dict(permitted=lambda d:1)]:
        with pytest.raises(PermissionError):
            read(reopened,store,a,**denied)
    store.revoke(turn(1))
    with pytest.raises(PermissionError):
        read(reopened,store,a)
    assert read(reopened,store,b,'chat-2')[1]==b'voice'


def test_signed_owner_must_match_configured_output_owner(store, outputs, monkeypatch):
    monkeypatch.setenv("COS_OWNER_PRINCIPAL", "robert")
    permitted = lambda dest: dest.owner == os.getenv("COS_OWNER_PRINCIPAL")
    with pytest.raises(PermissionError):
        begin(outputs, store, headers(store, 3), permitted=permitted, history=StubHistory("pending"))
    monkeypatch.setenv("COS_OWNER_PRINCIPAL", "fixture")
    batch = begin(outputs, store, headers(store, 4), permitted=permitted, history=StubHistory("pending"))
    batch.write("check.txt", b"ok")
    receipt = batch.publish()[0]
    store.end(turn(4))
    assert read(outputs, store, receipt, chat="chat-4") == ("check.txt", b"ok")
    with pytest.raises(PermissionError):
        read(outputs, store, receipt, chat="chat-3")


@pytest.mark.parametrize('change',[dict(read_only=True),dict(audience='other'),
    dict(source_ref={'conversation_id':'chat-1','turn_id':turn(2)}),dict(owner_request_id=None)])
def test_untrusted_destination(store,outputs,change):
    with pytest.raises(PermissionError):
        begin(outputs,store,headers(store,1,**change),permitted=allow,history=StubHistory("pending"))


@pytest.mark.parametrize('event',['stop','restart','expiry','revoked'])
def test_loss_before_commit(store,clock,outputs,event):
    rights=[True]
    batch=begin(outputs,store,headers(store,1),permitted=lambda _:rights[0],history=StubHistory("pending"))
    batch.write('report.md',b'private')
    if event=='stop':
        store.revoke(turn(1))
    elif event=='restart':
        store.start_epoch('next')
    elif event=='expiry':
        clock.t+=61
    else:
        rights[0]=False
    with pytest.raises((NotBound,PermissionError)):
        batch.write('late.md',b'late')
    with pytest.raises((NotBound,PermissionError)):
        batch.publish()
    assert batch.discard()==[]
    with outputs._tx() as db:
        assert db.execute('select count(*) from files').fetchone()==(0,)


def test_history_pair_and_stop(store,outputs,tmp_path,monkeypatch):
    from uuid import UUID
    from domains.cos.history import History,turn_id_for,push_raise
    monkeypatch.setattr(push_raise,'reply_saved',lambda *args:None)
    hist=History(tmp_path/'history','dev')
    def create(n,channel):
        cid=hist.create('fixture')['conversation_id']
        tid=turn_id_for(None)
        host_id=str(UUID(tid[2:]))
        hist.begin(dict(schema='minimoi.cos.send/1',conversation_id=cid,turn_id=tid,text='test',channel=channel))
        assert store.record(host_id, principal='fixture',origin='owner',scope='owner',
            audience=cid,agent_entry='cos-agent-a',session_user=USER,lifetime_s=60,
            owner_request_id='request-'+str(n),supersession_key='owner:'+cid,
            source_ref={'conversation_id':cid,'turn_id':tid})
        assert store.attach_run(host_id,RUN.format(n))
        sealed=dict(run_id=RUN.format(n),tool_call_id='write',instance_id=INST,
                    agent_id='cos-agent-a',session_user=USER)
        return cid,tid,host_id,begin(outputs,store,sealed,permitted=allow,history=hist)
    a,b,c = create(1,'web'),create(2,'voice'),create(3,'voice')
    for batch,text in zip((a,b,c),(b'typed',b'voice',b'stopped')):
        batch[3].write('report.md',text)
    hist.stop(c[0],c[1],lambda:store.revoke(c[2]))
    with pytest.raises(PermissionError):
        c[3].publish()
    c[3].discard()
    for (chat,tid,host,batch),text in [(b,b'voice'),(a,b'typed')]:
        ref=batch.publish()[0]['url'].split('/')[-1]
        def get():
            return download(outputs,store,ref,owner='fixture',chat=chat,permitted=allow,history=hist)
        with pytest.raises(PermissionError):
            get()
        hist.answer(chat,tid,'synthetic')
        store.end(host)
        assert get()==('report.md',text)

    chat,tid,host,batch = create(4,'web')
    batch.write('failed.md',b'failed')
    ref=batch.publish()[0]['url'].split('/')[-1]
    hist.fail(chat,tid,'upstream_error')
    store.end(host)
    for history in (hist,None):
        with pytest.raises(PermissionError):
            download(outputs,store,ref,owner='fixture',chat=chat,permitted=allow,history=history)


def test_missing_history(store,outputs):
    with pytest.raises(PermissionError):
        begin(outputs,store,headers(store,1),permitted=allow,history=None)


def test_checkpoint_outbox_collision(tmp_path):
    """Characterize the pinned legacy code before replacing shared collection."""
    from domains.cos.files import CosFiles
    files = CosFiles(tmp_path,tmp_path,'/in','/out')
    first,second = files.snapshot(),files.snapshot()
    path = tmp_path/'report.md'
    path.write_bytes(b'typed')
    a = files.delivered_since(first)[0]
    path.write_bytes(b'voice')
    b = files.delivered_since(second)[0]
    assert a['url']==b['url']
    assert files.resolve_download(a['path']).read_bytes()==b'voice'
