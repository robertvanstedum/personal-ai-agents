from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
import pytest
from tests.partnership.test_planning_studio import setup
from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_wait import PlanningWait,Request


@pytest.mark.parametrize('lead',['mc','cos'])
def test_real_read(setup, tmp_path, lead):
    repo,svc,call,remote,checkout=setup
    def read(who, args):
        result=call(who,'read',args)
        assert result.status_code==200,result.json
        return result.json
    src=read(lead,{'initiative_id':'INIT-2026-0001','document':'README.md'})
    req=Request(repo.principal,'synthetic',lead,'chat-A','work-A','request-A',
                src['initiative_id'],src['document'],src['revision'],src['repository_commit'])
    def restart(reader=read):
        return PlanningWait(Inbox(tmp_path/'wake.db',None),lambda r:r==req,reader)
    wait=restart()
    assert wait.register(req)=='waiting'
    assert restart().register(req)=='waiting'
    with pytest.raises(ValueError):
        wait.observe(replace(req,conversation='chat-B'))
    for key,value in [('revision','sha256:'+'f'*64),('repository_commit','0'*40),
                      ('document','OTHER.md'),('content',None)]:
        assert not restart(lambda *a:dict(src,**{key:value})).observe(req)
    assert not restart(lambda *a:{'result_digest':req.revision}).observe(req)
    assert list(restart().recover(req.principal,req.environment,lead))==[(req,'waiting')]
    assert not list(restart().recover('other',req.environment,lead))
    assert restart().observe(req)
    assert list(restart().recover(req.principal,req.environment,lead))==[(req,'ready')]
    assert restart().register(req)=='ready'
    assert not restart().observe(req)
    assert b'original' not in (tmp_path/'wake.db').read_bytes()


def test_race_stop_and_revoke(tmp_path):
    req=Request('owner','dev','mc','chat','work','request','INIT-2026-0001','README.md','sha256:'+'a'*64)
    doc=dict(initiative_id=req.initiative,document=req.document,revision=req.revision,repository_commit='e'*40,content='sample')
    inbox=Inbox(tmp_path/'inbox',None)
    w=PlanningWait(inbox,lambda r:True,lambda *a:doc)
    w.register(req)
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(w.observe,[req]*8))==1
    second=replace(req,request='other')
    w.register(second)
    def stop(*a):
        w.cancel(second)
        return doc
    assert not PlanningWait(inbox,lambda r:True,stop).observe(second)
    assert w.register(second)=='cancelled'
    third=replace(req,request='third')
    w.register(third)
    checks=iter([True,False])
    assert not PlanningWait(inbox,lambda r:next(checks),lambda *a:doc).observe(third)
    assert w.register(third)=='waiting'


def test_change_hint_then_single_claim(tmp_path):
    req=Request('owner','dev','cos','chat','work','request','INIT-2026-0001','README.md','sha256:'+'a'*64)
    doc=dict(initiative_id=req.initiative,document=req.document,revision=req.revision,repository_commit='e'*40,content='sample')
    def start():
        return PlanningWait(Inbox(tmp_path/'inbox',None),lambda r:True,lambda *a:doc)
    w=start()
    w.register(req)
    assert not w.on_change('owner','dev','mc',req.initiative,req.document)
    assert w.on_change('owner','dev','cos',req.initiative,req.document)==[req.identity]
    assert not start().on_change('owner','dev','cos',req.initiative,req.document)
    doc['revision']='sha256:'+'b'*64
    assert not start().claim(req)
    doc['revision']=req.revision
    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(w.claim,[req]*8))==1
    assert not start().claim(req)
    assert not list(start().recover('owner','dev','cos'))


def test_direct_claim_rechecks_rights_after_take(tmp_path,monkeypatch):
    req=Request('owner','dev','cos','chat','work','request','INIT-2026-0001','README.md','sha256:'+'a'*64)
    doc=dict(initiative_id=req.initiative,document=req.document,revision=req.revision,repository_commit='b'*40,content='sample')
    allowed=[True]
    wait=PlanningWait(Inbox(tmp_path/'inbox',None),lambda _:allowed[0],lambda *a:doc)
    wait.register(req)
    assert wait.observe(req)
    take=wait._take
    def revoke(*args):
        assert take(*args)
        allowed[0]=False
        return True
    monkeypatch.setattr(wait,'_take',revoke)
    assert not wait.claim(req)
    allowed[0]=True
    assert wait.status(req)=='ready'
