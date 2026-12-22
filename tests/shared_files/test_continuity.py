from dataclasses import replace
import os
import subprocess
import sys
import sqlite3
import pytest
from cryptography.fernet import Fernet, InvalidToken
from core.shared_files.continuity import Continuity, Context, Device

mc, cos = Context('MC','fixture'), Context('CoS','fixture')
allow = lambda c,s,op: c in (mc,cos)
def unexpected(*args):
    raise AssertionError('unexpected device write')


@pytest.fixture(params=['Planning','Professional'])
def trial(request,tmp_path):
    s = request.param
    job = Continuity(tmp_path/'journal', Fernet.generate_key(), mc.owner, allow)
    job.initialize()
    v = job.current(mc,s)
    return job,s,Device('fixture-'+s,v.path,v.data)


def test_process_loss_after_device_write(trial, tmp_path):
    job,s,d = trial
    old = job.current(mc,s)
    head = job.edit(cos,s,old.ref,b'from cloud')
    device = tmp_path/'apple'
    device.write_bytes(d.data)
    code = """
import sys,os
from pathlib import Path
from core.shared_files.continuity import *
p,s,name = sys.argv[1:]
p=Path(p)
job=Continuity(p/'journal',sys.stdin.buffer.read(),'fixture',lambda *a: True)
def crash(expected, data):
    assert (p/'apple').read_bytes() == expected.data
    (p/'apple').write_bytes(data)
    os._exit(37)
job.tick(Context('MC','fixture'),s,Device('fixture-'+s,name,(p/'apple').read_bytes()),crash)
"""
    result = subprocess.run([sys.executable,'-B','-c',code,str(tmp_path),s,d.name],input=job.key,timeout=15)
    assert result.returncode == 37 and device.read_bytes() == head.data
    d = replace(d,data=device.read_bytes())
    assert job.tick(mc,s,d,unexpected) == 'Verified'
    assert job.tick(mc,s,d,unexpected) == 'Verified'
    assert job.current(mc,s) == head
    with sqlite3.connect(job.path) as db:
        assert db.execute('select count(*) from checkpoints').fetchone()[0] == 3
    assert job.tick(mc,s,replace(d,data=b'from device'),unexpected) == 'Verified'
    assert job.current(cos,s).data == b'from device'


def test_concurrent_change_and_recovery(trial,tmp_path):
    job,s,d = trial
    v = job.current(mc,s)
    head = job.edit(mc,s,v.ref,b'cloud')
    with pytest.raises(IOError):
        job.tick(mc,s,d,lambda *_:False)
    assert job.tick(mc,s,replace(d,data=b'local'),unexpected)=='Conflict'
    archive = tmp_path/'archive'
    key = Fernet.generate_key()
    job.backup(archive,key)
    with pytest.raises(FileExistsError):
        job.backup(archive,key)
    job.path.rename(tmp_path/'offline')
    del job
    new = Continuity(tmp_path/'restored',Fernet.generate_key(),mc.owner,lambda *_:False)
    new.initialize(archive,key)
    with pytest.raises(PermissionError):
        new.current(mc,s)
    new.authorize = allow
    assert new.current(cos,s) == head
    assert new.tick(mc,s,d,unexpected) == 'Owner reconciliation pending'
    with new._db() as db:
        b,bridges=new._latest(db)
        assert [x.data for x in b.versions.values() if x.kind=='Conflict']==[b'local']
        assert b.versions[v.ref] == v and bridges[s].base == v.ref
        assert not b.grants
    with pytest.raises(PermissionError):
        Continuity(tmp_path/'wrong',Fernet.generate_key(),'different',allow).initialize(archive,key)
    with pytest.raises(InvalidToken):
        Continuity(tmp_path/'bad',Fernet.generate_key(),mc.owner,allow).initialize(archive,Fernet.generate_key())


@pytest.mark.parametrize('change',[dict(free=0),dict(verified=False),dict(uploaded=False),
    dict(awake=False),dict(data=None),dict(identity='foreign'),dict(name='renamed'),dict(deleted=True)])
def test_hold(trial,change):
    job,s,d=trial
    v=job.current(mc,s)
    assert job.tick(mc,s,replace(d,**change),unexpected)!='Verified'
    assert job.current(mc,s)==v
    if set(change) & {'name','identity','deleted'}:
        assert job.tick(mc,s,d,unexpected)=='Owner reconciliation pending'


def test_revocation(trial):
    job,s,d=trial
    v=job.current(mc,s)
    permits=iter([True,False])
    job.authorize=lambda c,space,op:next(permits) if op=='revise' else True
    with pytest.raises(PermissionError):
        job.tick(mc,s,replace(d,data=b'changed'),unexpected)
    assert job.current(mc,s)==v
    if s=='Professional':
        job.authorize=lambda *_:True
        with pytest.raises(PermissionError):
            job.current(replace(mc,private=False),s)


def test_watch(trial):
    job,s,d=trial
    delays, reports=[],[]
    class Stop:
        def is_set(self): return False
        def wait(self,delay):
            delays.append(delay)
            return len(delays)==10
    def read():
        if len(delays)!=7:raise IOError
        return d
    job.watch(mc,s,read,unexpected,Stop(),reports.append)
    assert delays==[1,2,4,8,16,32,60,60,1,2]
    assert reports[7]=='Verified'


def test_replication_boundary(trial):
    from threading import Event
    job,s,d=trial
    initial=job.current(mc,s)
    job.authorize=lambda c,space,op: op != 'replicate'
    with pytest.raises(PermissionError):
        job.tick(mc,s,replace(d,deleted=True),unexpected)
    job.authorize=allow
    assert job.tick(mc,s,d,unexpected)=='Verified'
    stop=Event()
    reports=[]
    def revoked_read():
        job.authorize=lambda c,space,op: op!='replicate'
        return replace(d,data=b'forbidden')
    job.watch(mc,s,revoked_read,unexpected,stop,reports.append)
    assert reports==['Access denied'] and job.current(mc,s)==initial
    if s=='Professional':
        job.authorize=lambda *_:True
        job.watch(replace(mc,private=False),s,unexpected,unexpected,stop,reports.append)
        assert reports==['Access denied']*2


def test_stop_during_read(trial):
    from threading import Event
    job,s,d=trial
    stop=Event()
    job.edit(cos,s,job.current(mc,s).ref,b'cloud')
    def read():
        stop.set()
        return d
    job.watch(mc,s,read,unexpected,stop,unexpected)
    with sqlite3.connect(job.path) as db:
        assert db.execute('select count(*) from checkpoints').fetchone()[0]==2


def test_final_guard(trial,tmp_path):
    job,s,d=trial
    permits=iter([True,False])
    job.authorize=lambda c,space,op:next(permits) if op=='replicate' else True
    with pytest.raises(PermissionError):
        job.tick(mc,s,replace(d,deleted=True),unexpected)
    job.authorize=allow
    assert job.tick(mc,s,d,unexpected)=='Verified'
    with pytest.raises(ValueError):
        job.backup(tmp_path/'bad',job.key.decode())
