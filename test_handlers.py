from test_confer_files import cos,folders
from test_sink import rig,store,clock,create_app,StoreWriter,TOKEN,sha256,sealed,RUN
from domains.cos.backends.openclaw_backend import OpenClawBackend
from domains.cos.binding import TurnBinder
from domains.cos.direct_voice import ChiefOfStaff
from turn_delivery import TurnDelivery
import pytest

OWNER={'X-Minimoi-Username':'fixture','X-Minimoi-User-Tier':'owner'}

@pytest.mark.parametrize('order',['web-first','voice-first','stop','orphan','web-finishes','voice-finishes'])
def test_delivery(cos,rig,monkeypatch,tmp_path,order):
    _,_,sink,hist=rig
    monkeypatch.setattr(cos,'_history',hist)
    monkeypatch.setattr(cos.model_route,'for_turn',lambda *a,**k:None)
    monkeypatch.setattr(cos,'_build_confer_context',lambda:dict(system_prompt='fixture',recent_memory=''))
    monkeypatch.setattr(cos,'_inc_chat',lambda:None)
    monkeypatch.setattr(cos,'_get_routing_receipt',lambda *a:None)
    monkeypatch.setattr(cos._cos_files,'turn_delivery',TurnDelivery(sink))
    monkeypatch.setattr(cos._cos_files,'snapshot',lambda:pytest.fail('shared outbox scan'))
    client=create_app(bindings=sink.bindings,writer=StoreWriter(tmp_path/'other','dev'),
        token_sha256=sha256(TOKEN.encode()).hexdigest(),wait_s=0,output_sink=sink).test_client()
    backend=OpenClawBackend(None,None,agent_id='cos-agent-a',binder=TurnBinder(sink.bindings),
                            output_sink=sink,gateway_token=TOKEN)
    web,voice=[hist.create('fixture')['conversation_id'] for _ in range(2)]
    from threading import Barrier,Event
    simultaneous=order.endswith('-finishes')
    both_staged=Barrier(2,timeout=8)
    first_saved=Event()
    def post(**kw):
        cid=kw['conversation_id']
        n={web:1,voice:2}[cid]
        session='agent:cos-agent-a:openai-user:'+backend._session_user(cid)
        kw['on_run'](RUN.format(n))
        response=client.post('/internal/cos/v1/tools/cos_output',headers=sealed(session=session,run=n),
            json={'arguments':dict(operation='stage',name='report.md',text='web' if n==1 else 'voice')})
        assert response.json['code']=='output_staged',response.json
        if simultaneous:
            both_staged.wait()
            if (order=='web-finishes') != (cid==web):
                assert first_saved.wait(8)
        return dict(object='chat.completion' ,model='openclaw/cos-agent-a',id=RUN.format(n),
                    choices=[dict(finish_reason='stop',message=dict(role='assistant',content='Here it is.'))])
    monkeypatch.setattr(backend,'_post_turn',post)
    monkeypatch.setattr(cos,'call_backend',backend.call_backend)
    def binding(n):
        return dict(origin='owner',principal='fixture',owner_request_id='req-'+str(n))
    adapter=ChiefOfStaff(store=None,process_turn=cos._process_confer_turn,briefing=None,memory=None,
        files=lambda:cos._cos_files,owner_turn=cos._voice_owner_turn,request_binding=lambda:binding(2))
    if order=='stop':
        original=hist.answer
        def stop_first(cid,tid,*args,**kw):
            if cid==voice:
                hist.stop(cid,tid,lambda:None)
            return original(cid,tid,*args,**kw)
        monkeypatch.setattr(hist,'answer',stop_first)
    def typed():
        body,code=cos._ui_turn(dict(conversation_id=web,text='create report'),binding(1))
        assert code==200 and body['files'][0]['name']=='report.md',body
    def spoken():
        result=adapter.typed_turn(voice,'fixture','12345678-1234-1234-1234-123456789abc',1,'consult','create report',item='t1')
        if order=='stop':
            assert not result.get('files') and 'Here it is' not in result.get('spoken',''),result
        else:
            assert result.get('files')==['report.md'],result
    if simultaneous:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures={'web-finishes':pool.submit(typed),'voice-finishes':pool.submit(spoken)}
            try:
                futures[order].result(timeout=12)
            finally:
                first_saved.set()
            for future in futures.values():
                future.result(timeout=12)
    else:
        for f in ([typed,spoken] if order=='web-first' else [spoken,typed]):
            f()
    http=cos.app.test_client()
    def listing(cid):
        response=http.get('/ui/files?conversation_id='+cid,headers=OWNER)
        assert response.status_code==200,response.data
        item,=response.json['files']
        assert item['url']=='files/'+item['path']+'?conversation_id='+cid
        return '/ui/'+item['url']
    if order=='stop':
        assert http.get('/ui/files?conversation_id='+voice,headers=OWNER).json['files']==[]
        assert http.get(listing(web),headers=OWNER).data==b'web'
        return
    a,b=listing(web),listing(voice)
    if order=='orphan':
        hist._turns_path(web).unlink()
        assert http.get(a,headers=OWNER).status_code==404
        assert http.get('/ui/files?conversation_id='+web,headers=OWNER).json['files']==[]
        assert http.get(b,headers=OWNER).data==b'voice'
        return
    assert a!=b
    for url,expected in [(a,b'web'),(b,b'voice')]:
        response=http.get(url,headers=OWNER)
        assert response.data==expected and 'no-store' in response.headers['Cache-Control']
        for h in ({},{**OWNER,'X-Minimoi-Username':'other'},{**OWNER,'X-Minimoi-User-Tier':'guest'}):
            assert http.get(url,headers=h).status_code in (403,404)
    assert http.get(a.replace(web,voice),headers=OWNER).status_code==404
    assert http.get('/ui/files/report.md',headers=OWNER).status_code==404
    sink.permitted=lambda dest:dest.chat==voice
    assert http.get(a,headers=OWNER).status_code==404
    assert http.get('/ui/files?conversation_id='+web,headers=OWNER).json['files']==[]
    assert http.get(b,headers=OWNER).data==b'voice'


def test_browser_path_contract():
    from pathlib import Path
    import subprocess
    page=Path('domains/cos/templates/cos_ui.html').read_text()
    assert page.count('downloadHref(f.path, f.conversation_id)')==2
    function=page[page.index('function downloadHref('):page.index('function appendMsg(')]
    js="const UI_BASE='/app/cos/ui/';"+function+'''
    const assert = require('node:assert/strict');
    const ref='turn/'+'a'.repeat(32);
    assert.equal(downloadHref(ref,'chat 1'),UI_BASE+'files/'+ref+'?conversation_id=chat%201');
    assert.equal(downloadHref('cos-work/id/report 1.md'),UI_BASE+'files/cos-work/id/report%201.md');
    '''
    subprocess.run(['node','-e',js],check=True)
