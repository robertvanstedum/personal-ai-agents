from contextlib import ExitStack, closing
from dataclasses import replace
import sqlite3
import pytest
from core.shared_files.broker import Broker, Context
from core.shared_files.dropbox_adapter import AppFolder,Folder,Gap
from core.shared_files.receipts import Receipts
from core.shared_files.simulation import SimulatedAppFolder
from core.shared_files.resolver import Resolver


@pytest.fixture(params=['Planning','Professional'])
def case(request, tmp_path):
    s = request.param
    f = Folder('fixture','App','dir','MiniMoi/'+('planning-studio' if s=='Planning'
               else 'minimoi-private/professional/Test'),s)
    src = SimulatedAppFolder(f)
    b = Broker(seed=False,owner='fixture')
    worker = Context('worker','fixture',purpose='sync')
    b.grant('worker',s,{'read'},purpose='sync')
    active = {}
    for name in ('MC','CoS'):
        b.grant(name,s,{'read'})
        active[name] = Context(name,'fixture',private=True,chat='private-'+name)
    clock = [1000]
    with ExitStack() as stack:
        def db(name):
            return stack.enter_context(closing(sqlite3.connect(tmp_path/name)))
        def restart():
            return AppFolder(f,src,b,worker,db('replica'),approved={s:f},clock=lambda:clock[0],
                             receipts=Receipts(db('witness'),b.owner,f))
        a = restart()
        def emit(data):
            v = src.emit('id','Synthetic-9001/Brief.md', data)
            a.receipts.record(v,data)
            n = len(src.events)
            a.receipts.seal('cursor-'+str(n),n)
        emit(b'one')
        assert a.poll()==60
        def bind(lead,adapter=a):
            return Resolver(adapter,active[lead],lambda:active[lead])
        yield a,emit,bind,active,restart,clock


def test_two_leads(case):
    a,emit,bind,active,restart,clock=case
    r=bind('MC')
    hit,=r.find('synthetic-9001')
    assert hit.checked_utc_epoch==1000 and 'Synthetic' in hit.source
    other=bind('CoS',restart())
    assert other.find('brief')==(hit,)
    assert other.read(hit.reference)==r.read(hit.reference)==b'one'
    emit(b'two')
    with pytest.raises(Gap):r.find('brief')
    assert a.poll()==60
    with pytest.raises(PermissionError):other.read(hit.reference)
    assert other.read(r.find('brief')[0].reference)==b'two'
    emit(None)
    assert a.poll()==60 and not r.find('brief')


@pytest.mark.parametrize('change',[dict(private=False),dict(private=1),dict(chat='other'),dict(owner='x'),
                                   dict(actor='CoS'),dict(purpose='sync')])
def test_binding(case,change):
    a,emit,bind,active,*_=case
    r=bind('MC')
    active['MC']=replace(active['MC'],**change)
    with pytest.raises(PermissionError):r.find('brief')


@pytest.mark.parametrize('fault',['turn','permission','device','new-receipt','expired','clock'])
def test_during_read(case,fault):
    a,emit,bind,active,restart,clock=case
    r=bind('CoS')
    ref=r.find('brief')[0].reference
    def interrupt(_):
        if fault=='turn':active['CoS']=None
        if fault=='permission':a.broker.grant('CoS',a.folder.workspace,set())
        if fault=='device':a.transport.denied.add('id')
        if fault=='new-receipt':emit(b'two')
        if fault=='expired':clock[0]+=300
        if fault=='clock':clock[0]-=1
    a.transport.on_download=interrupt
    with pytest.raises((PermissionError,Gap)):r.read(ref)


def test_missing_witness(case):
    a,emit,bind,*_=case
    r=bind('MC')
    a.receipts=None
    with pytest.raises(PermissionError):r.find('brief')
