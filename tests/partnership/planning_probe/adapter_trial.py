"""Offline transport boundary. The pinned adapters receive only synthetic work."""
import json
from types import SimpleNamespace
from domains.cos.backends.openclaw_backend import OpenClawBackend
from minimoi_portal.guild_ui.mc import TurnRequest
from minimoi_portal.guild_ui.mc.openclaw import OpenClawMasterCraftsman


def owner_input(snapshot,ask_no=None):
    rows=snapshot['messages']
    first=rows[0]
    if first['kind']!='request' or first['no']!=1:
        raise ValueError('original request unavailable')
    # Trial only for one owner. Never grant system role to conversation text.
    selected=[dict(no=m['no'],kind=m['kind'],text=m['body'])
              for m in rows if m['author']==first['author'] and m['kind'] in ('request','note')]
    packet=dict(revision=snapshot['work']['head'],owner_messages=selected)
    if ask_no is not None:
        ask,=[m for m in rows if m['no']==ask_no and m['kind']=='ask']
        packet['review_request']=dict(no=ask_no,text=ask['body'],previous_answer=ask['reply_no'])
    return json.dumps(packet,ensure_ascii=False)


def scripted_turn(request,snapshot,expected,*,ask_no=None):
    prompt=owner_input(snapshot,ask_no)
    answer='Controlled answer' if ask_no is None else f'Controlled answer to #{ask_no}'
    calls=[]
    def forbidden(*args,**kw):
        raise AssertionError('unexpected side effect')
    def post(url,**kw):
        assert not calls and url.endswith('/chat/completions')
        body=json.loads(kw['data']) if 'data' in kw else kw['json']
        calls.append(body)
        user=[m['content'] for m in body['messages'] if m['role']=='user']
        assert user==[prompt]
        decoded=json.loads(user[0])
        assert [m['text'] for m in decoded['owner_messages']]==expected
        if ask_no is not None:
            assert decoded['review_request']['no']==ask_no
            assert all(m['target']==request.lead for m in snapshot['messages'] if m['no']==ask_no)
        assert decoded['revision']==snapshot['work']['head']
        assert all('Staging only' not in m['content'] for m in body['messages'] if m['role']!='user')
        reply={'id':'chatcmpl_89d380c3-e52e-49ce-8f61-c283cf52b122','object':'chat.completion',
               'model':body['model'],'created':1790640000,
               'choices':[{'index':0,'message':{'role':'assistant','content':answer},'finish_reason':'stop'}]}
        return SimpleNamespace(status_code=200,headers={},text=json.dumps(reply),json=lambda:reply)
    if request.lead=='cos':
        adapter=OpenClawBackend(write_memory=forbidden,dispatch_tool=forbidden,
            gateway_url='http://cos-agent-a:18789/v1',gateway_token='fixture',agent_id='cos-agent-a',
            model_label='fixture',http_post=post)
        text=adapter.call_backend(prompt,{'confer':{'conversation_id':request.conversation}}, {})
    elif request.lead=='mc':
        adapter=OpenClawMasterCraftsman('http://mc-agent:18789/v1','fixture',http_get=forbidden,http_post=post)
        result=adapter.turn(TurnRequest(request.conversation,prompt,request.identity))
        assert result.status=='answered',result.failure_class
        text=result.text
    else:
        raise ValueError('unknown host')
    assert len(calls)==1 and text==answer
    return text
