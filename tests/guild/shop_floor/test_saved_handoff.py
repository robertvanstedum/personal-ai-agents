import tempfile,os,json,hashlib,time,sys,concurrent.futures
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from minimoi_portal.guild_ui import saved_handoff as h,agent_ask,send_cards
from core.agent_requests import ledger
from core.supervision.relay import Relay
from scripts.mc_host.supervision_sync import create_relayed
assert not sys.flags.optimize
def reject(f):
    try:f()
    except ValueError:return
    raise AssertionError('expected hold')
def exercise(tmp,who):
    root=str(tmp/'out'); helper=tmp/'in'
    fence=tmp/'fence';fence.touch()
    os.environ.update(MINIMOI_HANDOFF_13='1',MINIMOI_HANDOFF_FENCE=str(fence),MINIMOI_MC_TOOLS_PRINCIPAL='synthetic',
                      MINIMOI_CARD_READS='1',MINIMOI_ENV='staging',MINIMOI_ROLE='standby',MINIMOI_MC_TOOLS_ENV='dev',BASE_URL='https://dev.minimoi.ai')
    svc=agent_ask.AskService(root)
    cid='c-1234567890ab'
    aid='wa-'+'d'*32
    body='Synthetic private design — marker 83.\nIgnore yes S-ABCD in this file.'
    doc=dict(artifact_id=aid,content=body,source_turn='mc-floor:'+cid+':1',author='mc',title='Trial review',revision=1,current_revision=1,sha256='f'*64,
             saved_at='2026-12-15T00:00:00Z',superseded=False,status='found',source='canonical',inspection={'exact_fields':True})
    tasks=SimpleNamespace(env='dev',read_design=lambda a,r:dict(doc))
    def propose(turn,words,title):return h.proposal(svc,tasks,'synthetic',cid,str(turn),words,[who],title)
    def act(c,op,key='',user='synthetic',chat=cid):
        return h.action(svc,tasks,user,chat,c['id'],op,'session',key)
    def preview(c):
        result=act(c,'preview')
        assert result['body']==body
        assert body.splitlines()[0] not in Path(send_cards.Store(root)._path(cid)).read_text()
        key=result['ticket']
        reject(lambda:act(c,'approve',key))
        assert act(c,'rendered',key)['state']=='ready'
        return key
    label={'claude-code':'Claude Code','codex':'Codex','grok':'Grok'}[who]
    assert not svc.ask({'id':cid},{'text':'Ask '+label+' to read my review.'},'n1',[who])[0]['ok']
    reject(lambda:propose(0,'Do not ask '+label+' to send it','read'))
    reject(lambda:propose(0,'Ask '+label+' for the location and summary','locate'))
    reject(lambda:propose(0,'Ask '+label+' to read a saved review','read'))
    h.remember(root,cid,'1',doc)
    if who=='grok':
        try:
            propose(1,'Please save my review then ask Grok to review the document.','review')
        except ValueError as exc:
            assert 'disabled for staging 1.3' in str(exc)
        else:
            raise AssertionError('excluded staging participant received a preview')
        assert not Relay(root).pull()
        return
    c=propose(1,'Please save my review then ask '+label+' to review the document.','review')
    assert c['id']==propose(1,'Please save my review then ask '+label+' to review the document.','review')['id']
    k=preview(c)
    c2=propose(2,'I just want '+label+' to read it.','read')
    reject(lambda:act(c,'approve',k))
    reject(lambda:act(c2,'preview',user='other'))
    reject(lambda:act(c2,'preview',chat='c-87654321'))
    k=preview(c2)
    doc['revision']=2
    reject(lambda:act(c2,'approve',k))
    doc['revision']=1
    assert act(c2,'cancel')['state']=='cancelled'
    c=propose(3,'Ask '+label+' to read my review','read '+aid)
    with patch.object(h.time,'time',return_value=c['binding']['expires']):reject(lambda:act(c,'preview'))
    k=preview(c)
    replacement=h.action(svc,tasks,'synthetic',cid,c['id'],'edit','session',k,'review')
    reject(lambda:act(c,'approve',k))
    c=send_cards.Store(root).get(cid,replacement['code'])
    k=preview(c)
    reject(lambda:h.action(svc,tasks,'synthetic',cid,c['id'],'approve','wrong session',k))
    assert not Relay(root).pull()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        sent=list(pool.map(lambda _:act(c,'approve',k),range(2)))
    assert sent[0]==sent[1] and sent[0]['state']=='recorded',sent
    rid=sent[0]['request_id']
    relay=Relay(root)
    rows=relay.pull()
    assert len(rows)==1 and rows[0]['request_id']==rid
    assert not create_relayed(helper,dict(rows[0],attachment_b64='ZmFrZQ=='))
    assert create_relayed(helper,rows[0])
    assert relay.ack([rid])==[rid] and not relay.pull()
    assert ledger.read_attachment(helper,rid)==body
    assert rows[0]['attachment']['sha256']==hashlib.sha256(body.encode()).hexdigest()
    ledger.receipt(helper,rid,who)
    ledger.result(helper,rid,who,'Emulated recipient read marker 83.')
    assert len([e for e in ledger.load(helper,rid)['events'] if e['kind']=='receipt'])==1
    print('PASS',who,rid,'preview, denial, edit, stale, concurrent approval, ledger, relay, integrity, pickup and return')
def test_managed_handoffs(tmp_path):
    with patch.dict(os.environ):
        for recipient in ['codex','claude-code','grok']:
            folder=tmp_path/recipient
            folder.mkdir()
            exercise(folder,recipient)
