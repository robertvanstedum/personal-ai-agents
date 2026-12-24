from dataclasses import replace
from hashlib import sha256
import sqlite3
import pytest
from core.shared_files.broker import Broker,Context
from core.shared_files.dropbox_adapter import Folder,AppFolder,Gap
from core.shared_files.receipts import Receipts
from core.shared_files.simulation import SimulatedAppFolder


@pytest.fixture(params=['Planning','Professional'])
def case(tmp_path,request):
    space=request.param
    root='MiniMoi/planning-studio' if space=='Planning' else 'MiniMoi/minimoi-private/professional/Test'
    folder=Folder('fixture','app','dir',root,space)
    source=SimulatedAppFolder(folder)
    def forbidden(*args):
        raise AssertionError('cannot ask provider to certify its own history')
    source.coverage=forbidden
    broker=Broker(seed=False,owner='fixture')
    worker=Context('sync-worker',owner='fixture',purpose='sync')
    broker.grant(worker.actor,space,{'read'},purpose='sync')
    opened=[]
    def connect(name):
        db=sqlite3.connect(tmp_path/name)
        opened.append(db)
        return db
    def setup(enabled=True):
        r=Receipts(connect('independent'),broker.owner,folder) if enabled else None
        return AppFolder(folder,source,broker,worker,connect('replica'),
                         approved={space:folder},receipts=r)
    try:
        yield source,setup
    finally:
        for db in opened:db.close()


def send(source,adapter,data):
    v=source.emit('a','Plan.md',data)
    adapter.receipts.record(v,data)
    return v


def test_only_deletion(case):
    source,setup=case
    a=setup()
    for data in (b'a',b'b',b'c',None):
        v=send(source,a,data)
        a.receipts.record(v,data)
    a.receipts.seal('cursor-4',4)
    a=setup()
    assert a.poll()==60 and not a.alert
    assert a.db.execute('select payload from versions order by seq').fetchall()==[(b'a',),(b'b',),(b'c',),(None,)]
    assert a.poll()==60 and a.db.execute('select count(*) from versions').fetchone()==(4,)
    with pytest.raises(PermissionError):setup(False)


@pytest.mark.parametrize('fault',['missing','altered','unsealed','wrong-root','outage'])
def test_retain_cursor(case,fault):
    source,setup=case
    a=setup()
    send(source,a,b'a')
    a.receipts.seal('cursor-1',1)
    assert a.poll()==60
    v=send(source,a,b'b')
    send(source,a,b'c')
    send(source,a,None)
    if fault!='unsealed':a.receipts.seal('cursor-4',4)
    if fault=='missing':source.omit.add(v.rev)
    if fault=='altered':
        source.events[1]=replace(v,sha256=sha256(b'x').hexdigest())
        source.content['a',v.rev]=b'x'
    if fault=='wrong-root':source.events[1]=replace(v,path='elsewhere')
    if fault=='outage':source.history_available=False
    assert a.poll()==1 and a.alert and a.cursor=='cursor-1'
    assert a.db.execute('select payload from versions').fetchall()==[(b'a',)]
    source.events[1]=v
    source.content['a',v.rev]=b'b'
    source.omit.clear()
    source.history_available=True
    a=setup()
    a.receipts.seal('cursor-4',4)
    assert a.poll()==60 and not a.alert and a.cursor=='cursor-4'


def test_bad_receipt(case):
    source,setup=case
    a=setup()
    v=send(source,a,b'a')
    with pytest.raises(Gap):a.receipts.record(replace(v,path=v.path+'x'),b'a')
    with pytest.raises(Gap):a.receipts.seal('cursor-2',2)
    with pytest.raises(PermissionError):Receipts(a.receipts.db,'someone-else',a.folder)


def test_same_file(case,tmp_path):
    source,setup=case
    a=setup()
    db=sqlite3.connect(tmp_path/'independent')
    try:
        with pytest.raises(PermissionError):
            AppFolder(a.folder,source,a.broker,a.worker,db,approved=a.approved,receipts=a.receipts)
    finally:
        db.close()


def test_stale_page(case):
    from core.shared_files.dropbox_adapter import Page
    source,setup=case
    a=setup()
    send(source,a,b'a')
    a.receipts.seal('cursor-1',1)
    assert a.poll()==60
    send(source,a,b'b')
    assert a.alert=='receipt-gap'
    source.list_folder=lambda *args:[Page((),'cursor-1',False)]
    assert a.poll()==1 and a.alert and a.cursor=='cursor-1'


def test_receipt_during_download(case):
    source,setup=case
    a=setup()
    send(source,a,b'a')
    a.receipts.seal('cursor-1',1)
    source.on_download=lambda _:send(source,a,b'b')
    assert a.poll()==1 and a.cursor is None
    assert not a.db.execute('select * from versions').fetchall()
    source.on_download=None
    a.receipts.seal('cursor-2',2)
    assert a.poll()==60 and not a.alert
