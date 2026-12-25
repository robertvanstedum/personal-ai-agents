from hashlib import sha256
from uuid import UUID
import pytest
from domains.cos.history import History, turn_id_for, push_raise
from domains.cos.tool_listener import create_app
from test_cos_tool_listener import TOKEN, sealed, StoreWriter
from test_cos_binding import store, clock, USER, RUN
from output_sink import OutputSink
from bound_outputs import download
from turn_outputs import Outputs


@pytest.fixture
def rig(store, tmp_path, monkeypatch):
    monkeypatch.setattr(push_raise,'reply_saved',lambda *args:None)
    hist = History(tmp_path/'history','dev')
    outputs = Outputs(tmp_path/'output.sqlite')
    sink = OutputSink(outputs,store,hist,lambda dest: dest.owner=='fixture')
    client = create_app(bindings=store,writer=StoreWriter(tmp_path/'store','dev'),token_sha256=sha256(TOKEN.encode()).hexdigest(),
                        wait_s=0,output_sink=sink).test_client()

    def start(n,channel,read_only=False):
        cid=hist.create('fixture')['conversation_id']
        tid=turn_id_for(None)
        key=str(UUID(tid[2:]))
        hist.begin(dict(schema='minimoi.cos.send/1',conversation_id=cid,turn_id=tid,text='test',channel=channel))
        assert store.record(key, principal='fixture',origin='owner',scope='owner',
            audience=cid,agent_entry='cos-agent-a',session_user=USER,lifetime_s=60,read_only=read_only,
            owner_request_id='request-'+str(n),supersession_key='owner:'+cid,
            source_ref={'conversation_id':cid,'turn_id':tid})
        assert store.attach_run(key,RUN.format(n))
        sink.start(key)
        return cid,tid,key

    def send(n,call='c1',**changes):
        args=dict(operation='stage',name='report.md',text='typed' if n==1 else 'voice')
        args.update(changes)
        return client.post('/internal/cos/v1/tools/cos_output',headers=sealed(run=n,call=call),
                           json={'arguments':args}).get_json()
    return start,send,sink,hist


def test_pair(rig):
    start,send,sink,hist=rig
    a,b=start(1,'web'),start(2,'voice')
    for n in (1,2):
        assert send(n)['code']=='output_staged'
        assert send(n,name='second.md')['status']=='refused'
    for (cid,tid,key),expected in [(b,b'voice'),(a,b'typed')]:
        receipt,=sink.finish(key,publish=True)
        assert send(1 if key==a[2] else 2,'late')['status']=='refused'
        hist.answer(cid,tid,'saved')
        sink.bindings.end(key)
        assert download(sink.outputs,sink.bindings,receipt['url'].split('/')[-1],
                        owner='fixture',chat=cid,history=hist,permitted=sink.permitted)==('report.md',expected)


@pytest.mark.parametrize('args',[{'path':'/out/report.md'},{'name':'../report.md'},
    {'turn_id':'other'},{'name':'/out/report.md'},{'name':'folder/report.md'},{'operation':'publish'}])
def test_no_destination_arguments(rig,args):
    start,send,sink,hist=rig
    _,_,key=start(1,'web')
    assert send(1,**args)['status']=='refused'
    assert sink.finish(key,publish=False)==[]


def test_stop_and_read_only(rig):
    start,send,sink,hist=rig
    a=start(1,'web')
    start(2,'voice',True)
    assert send(2)['code']=='read_only'
    assert send(1)['code']=='output_staged'
    hist.stop(a[0],a[1],lambda:sink.bindings.revoke(a[2]))
    assert send(1,'late')['status']=='refused'
    with pytest.raises(PermissionError):
        sink.finish(a[2],publish=True)
    with sink.outputs._tx() as db:
        assert db.execute('SELECT count(*) FROM files').fetchone()==(0,)


@pytest.mark.parametrize('scope',['turn','run'])
def test_draft_cannot_stage(rig,monkeypatch,scope):
    from core.pending_actions import draft
    start,send,sink,hist=rig
    _,_,key=start(1,'web')
    if scope=='turn':
        monkeypatch.setattr(draft,'turn_marked',lambda tid:tid==key)
    else:
        monkeypatch.setattr(draft,'run_blocked',lambda run:run==RUN.format(1))
    assert send(1)['code']=='draft'
    assert sink.finish(key,publish=False)==[]


def test_duplicate_name(rig):
    start,send,sink,hist=rig
    _,_,key=start(1,'web')
    assert send(1)['code']=='output_staged'
    assert send(1,'c2',text='replace')['status']=='refused'
    assert len(sink.finish(key,publish=True))==1


@pytest.mark.parametrize('channel',['web','voice'])
@pytest.mark.parametrize('outcome',['stop','length','exception','wrong_run','wrong_model','refusal','deep','stale'])
def test_backend_lifecycle(rig,monkeypatch,channel,outcome,tmp_path):
    from domains.cos.backends.openclaw_backend import OpenClawBackend
    from domains.cos.binding import TurnBinder
    from domains.cos.history import backend_session
    start,send,sink,hist=rig
    cid=hist.create('fixture')['conversation_id']
    tid=turn_id_for(None)
    key=str(UUID(tid[2:]))
    hist.begin(dict(schema='minimoi.cos.send/1',conversation_id=cid,turn_id=tid,text='test',channel=channel))
    backend=OpenClawBackend(None,None,agent_id='cos-agent-a',binder=TurnBinder(sink.bindings),
                            output_sink=sink,gateway_token=TOKEN)
    session='agent:cos-agent-a:openai-user:'+backend._session_user(backend_session(cid))
    client=create_app(bindings=sink.bindings,writer=StoreWriter(tmp_path/'store2','dev'),
                      token_sha256=sha256(TOKEN.encode()).hexdigest(),wait_s=0,output_sink=sink).test_client()
    context=dict(confer=dict(receipt_id=key,conversation_id=backend_session(cid)),
                 binding=dict(principal='fixture',origin='owner',owner_request_id='request',
                              history=dict(conversation_id=cid,turn_id=tid)))
    deep = outcome in ('deep','stale')
    if deep:
        from contextvars import ContextVar
        from domains.cos.backends import openclaw_backend
        from core.model_routes.depth_control import ControlBuffer
        from test_cos_binding import terminal_receipt
        route=dict(route_id='quick',depth=dict(allow_continuation=True,
            continuation_route=dict(route_id='deep',provider='fixture',model='fake')))
        monkeypatch.setattr(openclaw_backend,'turn_route',ContextVar('route',default={'route':route}))
        monkeypatch.setattr(ControlBuffer,'finish',lambda self,**kw:True)
    def post(**kw):
        run=2 if deep and 'model' in kw else 1
        kw['on_run'](RUN.format(run))
        if deep and run==1:
            assert sink.bindings.record_terminal(terminal_receipt(session=session))
            return dict(choices=[dict(finish_reason='stop',message=dict(content='continue'))])
        args=dict(operation='stage',name='report.md',text=channel)
        response=client.post('/internal/cos/v1/tools/cos_output',headers=sealed(session=session,run=run),
                             json={'arguments':args})
        assert response.json['code']=='output_staged',response.json
        if outcome=='exception':
            raise TimeoutError
        return dict(object='chat.completion',model='wrong' if outcome=='wrong_model' else 'openclaw/cos-agent-a',
                    id=RUN.format(2 if outcome in ('wrong_run','deep') else 1),
                    choices=[dict(finish_reason='length' if outcome=='length' else 'stop',
                                  message=dict(role='assistant',content='saved',refusal=outcome=='refusal'))])
    monkeypatch.setattr(backend,'_post_turn',post)
    from domains.cos.confer_service import ConferTurnRequest, ConferTurnService
    service=ConferTurnService(call_backend=backend.call_backend,
        build_context=lambda:dict(system_prompt='test',recent_memory=''),
        increment_chat=lambda:None,backend_metadata=lambda:('fixture','fixture'))
    request=ConferTurnRequest(text='test',channel='html_voice' if channel=='voice' else 'html_text',
        turn_id=key,conversation_id=backend_session(cid),binding=context['binding'])
    if outcome=='exception':
        with pytest.raises(TimeoutError):
            service.handle(request)
    else:
        result=service.handle(request)
        assert 'files' not in result.public_dict() and 'output_receipts' not in result.public_dict()
    if outcome in ('stop','deep'):
        ref,=result.output_receipts
        hist.answer(cid,tid,'saved')
        assert download(sink.outputs,sink.bindings,ref['url'].split('/')[-1],
                        owner='fixture',chat=cid,history=hist,permitted=sink.permitted)[1]==channel.encode()
    else:
        if outcome!='exception':
            assert not result.output_receipts
        with sink.outputs._tx() as db:
            assert db.execute('SELECT count(*) FROM files').fetchone()==(0,)
