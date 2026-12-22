from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import sqlite3

import pytest
from turn_outputs import Outputs, Destination

a = Destination('fixture','typed','A')
b = Destination('fixture','voice','B')


def get(store,receipt,allowed):
    return store.download(receipt['url'].split('/')[-1],permitted=allowed,deliver=lambda name,data:data)


def test_interleave(tmp_path):
    path=tmp_path/'outputs'
    store=Outputs(path)
    wa,wb=store.begin(a),store.begin(b)
    wa('report.md',b'one')
    wb('report.md',b'two')
    rb,=store.finish(b,publish=True)
    ra,=store.finish(a,publish=True)
    assert ra['url']!=rb['url']
    fresh=Outputs(path)
    assert get(fresh,ra,lambda d:d==a)==b'one'
    assert get(fresh,rb,lambda d:d==b)==b'two'
    for check in [lambda d:d==b,lambda d:False,lambda d:1]:
        with pytest.raises(PermissionError):
            get(fresh,ra,check)
    with pytest.raises(PermissionError):
        wa('report.md',b'late')
    with pytest.raises(sqlite3.IntegrityError):
        fresh.begin(a)


def test_stop(tmp_path):
    store=Outputs(tmp_path/'outputs')
    write=store.begin(a)
    write('a',b'first')
    with sqlite3.connect(store.path) as db:
        ref,=db.execute('SELECT id FROM files').fetchone()
    with pytest.raises(PermissionError):
        store.download(ref,permitted=lambda _:True,deliver=lambda *args:args)
    assert store.finish(a,publish=False)==[]
    with pytest.raises(PermissionError):
        write('b',b'late')
    with pytest.raises(PermissionError):
        store.finish(a,publish=True)


def test_simultaneous_stop_publish(tmp_path):
    store=Outputs(tmp_path/'outputs')
    write=store.begin(a)
    write('a',b'A')
    write('b',b'B')
    barrier=Barrier(2)
    def close(publish):
        barrier.wait(timeout=3)
        try:
            return store.finish(a,publish=publish)
        except PermissionError:
            return None
    with ThreadPoolExecutor(2) as pool:
        result=list(pool.map(close,[True,False]))
    assert result.count(None)==1
    if result[0] is not None:
        assert [get(store,r,lambda d:d==a) for r in result[0]]==[b'A',b'B']
    else:
        assert result[1]==[]


@pytest.mark.parametrize('name',['../x','x/y','.secret','x\\y','a\r\nb','\u202ex',''])
def test_name(tmp_path,name):
    write=Outputs(tmp_path/'outputs').begin(a)
    with pytest.raises(ValueError):
        write(name,b'x')


def test_download_does_not_hold_up_other_stop(tmp_path):
    store=Outputs(tmp_path/'outputs')
    store.begin(a)('one',b'1')
    store.begin(b)('two',b'2')
    receipt,=store.finish(a,publish=True)
    def deliver(name,data):
        assert store.finish(b,publish=False)==[]
        return data
    assert store.download(receipt['url'].split('/')[-1],permitted=lambda d:d==a,deliver=deliver)==b'1'
