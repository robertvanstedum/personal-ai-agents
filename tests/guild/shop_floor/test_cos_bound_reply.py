from types import SimpleNamespace
import pytest
from domains.cos.mc_send import parse
from minimoi_portal.guild_ui import work_threads as w, handoff_continuity as h
from core.agent_requests import ledger as ar

def test_canonical_reply_resolves_one_live_question_only(tmp_path,monkeypatch):
    monkeypatch.setenv('MINIMOI_ENV','staging')
    monkeypatch.setenv('MINIMOI_THREAD_RECHECK','1')
    monkeypatch.setenv('MINIMOI_WORK_THREADS','trial')
    monkeypatch.setattr(h,'enabled',lambda:True)
    monkeypatch.setattr(w,'enabled',lambda:True)
    cid='c-123456789abc'
    root=str(tmp_path)
    target='codex'
    rid=w.request_id('work',3,target)
    ar.create_request(root,request_id=rid,frm='mc',to=target,action='Colour?',conversation_id=cid,origin='owner_message_via_mc',attachment={'name':'thread-T-12345678-to-3.txt','text':'Question'})
    ar.receipt(root,rid,target)
    ar.needs_you(root,rid,target,'Which colour?')
    eid=ar.load(root,rid)['needs_you']['event_id']
    asks=[{'work':'work','target':target,'no':3}]
    markers=[]
    def post(*a,**kw):
        markers.append(a)
        return {'ref':'T-12345678','created':True}
    state={'state':'open'}
    store=SimpleNamespace(find=lambda *a:'work',pending=lambda *a:asks,read=lambda *a:{'work':state},post=post)
    monkeypatch.setattr(w,'client',lambda:store)
    monkeypatch.setattr(w,'mirror',lambda *a:{'work':'work','no':5})
    svc=SimpleNamespace(root=root,scrub=lambda text:text,listening=lambda who:True)
    reader=lambda *a:[{'who':target,'request_id':f'reqnu-{rid}-{eid}','record_mode':'on_record','author_kind':'agent'}]
    def submit():
        words=parse('Ask MC to reply to Codex: teal-9')['words']
        return w.thread_reply(svc,reader,cid,'cos-'+'a'*40,words,[target],record=True)
    asks.append(dict(asks[0],no=6))
    with pytest.raises(ValueError):submit()
    asks.pop()
    state['state']='stopped'
    with pytest.raises(ValueError):submit()
    state['state']='open'
    assert not markers
    assert submit()['request_id']==h.reply_id(rid,eid,target)
    assert len(markers)==1 and eid in markers[0][4]
    ar.needs_you(root,rid,target,'Which colour now?')
    with pytest.raises(ValueError):submit()
    assert len(markers)==1
