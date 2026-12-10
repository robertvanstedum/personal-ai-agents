from dataclasses import replace
import os
from pathlib import Path

import pytest
from services.agent_executor_linux.physical import PhysicalEvidence,CgroupWitness,parent_relative,LinuxCgroups
from services.agent_executor_linux.docker_api import EngineUnavailable


def witness():
    return CgroupWitness('a'*64,'sha256:'+'b'*64,'boot',1,'0:1','/minimoi.slice/minimoi-exec.slice/minimoi-exec-cli.slice',3,4,123,456,'/member')


def test_physical_witness_atomic_immutable_and_no_overwrite(tmp_path):
    root=tmp_path/'physical';root.mkdir(mode=0o700)
    store=PhysicalEvidence(root);w=witness();store.retain(w);store.retain(w)
    assert store.load(w.container_id)==w
    with pytest.raises(EngineUnavailable):store.retain(replace(w,pid=999))
    assert store.load(w.container_id)==w
    assert sorted(p.name for p in root.iterdir())==['.physical.lock',w.container_id+'.json']
    assert (root/(w.container_id+'.json')).stat().st_mode & 0o077==0


def test_physical_store_refuses_symlink_and_hardlink(tmp_path):
    root=tmp_path/'physical';root.mkdir(mode=0o700);store=PhysicalEvidence(root);w=witness()
    target=tmp_path/'target';target.write_text('{}')
    (root/(w.container_id+'.json')).symlink_to(target)
    with pytest.raises(OSError):store.load(w.container_id)
    (root/(w.container_id+'.json')).unlink();store.retain(w)
    os.link(root/(w.container_id+'.json'),root/'extra')
    with pytest.raises(EngineUnavailable):store.load(w.container_id)


def test_systemd_parent_shape_and_missing_proof():
    assert parent_relative('minimoi-exec-cli.slice')=='/minimoi.slice/minimoi-exec.slice/minimoi-exec-cli.slice'
    assert LinuxCgroups().empty(None,'a'*64,{},None) is False
    with pytest.raises(EngineUnavailable):parent_relative('../system.slice')


def test_kernel_capture_binds_pid_membership_boot_mount_and_parent(tmp_path,monkeypatch):
    from services.agent_executor_linux import physical
    from tests.agent_executor_linux.test_config import resolved_pair
    _,pair=resolved_pair();resolved=pair['cli'];cid='a'*64
    root=tmp_path/'parent';root.mkdir();(root/'cgroup.events').write_text('populated 1\nfrozen 0\n')
    kernel=LinuxCgroups();relative=parent_relative(resolved.cgroup_parent)
    monkeypatch.setattr(kernel,'_boot',lambda:'boot-1')
    monkeypatch.setattr(kernel,'_mount',lambda path:(22,'0:44'))
    def parent(path):
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY);return fd,os.fstat(fd)
    monkeypatch.setattr(kernel,'_parent',parent)
    statline='123 (worker) S '+' '.join(['0']*18+['456'])
    def read(path,limit=16384):
        if path.endswith('/stat'):return statline
        if path.endswith('/cgroup'):return '0::'+relative+'/docker-'+cid+'.scope\n'
        raise AssertionError(path)
    monkeypatch.setattr(physical,'read_bounded',read)
    record=kernel.capture(cid,resolved.plan,resolved,123)
    assert record.pid==123 and record.start_ticks==456 and record.mount_id==22
    assert kernel.empty(record,cid,resolved.plan,resolved) is False
    (root/'cgroup.events').write_text('populated 0\nfrozen 0\n')
    assert kernel.empty(record,cid,resolved.plan,resolved) is True
    monkeypatch.setattr(kernel,'_boot',lambda:'boot-2')
    assert kernel.empty(record,cid,resolved.plan,resolved) is False


def test_cgroup_capture_rejects_wrong_container_membership(tmp_path,monkeypatch):
    from services.agent_executor_linux import physical
    from tests.agent_executor_linux.test_config import resolved_pair
    _,pair=resolved_pair();r=pair['cli'];kernel=LinuxCgroups()
    monkeypatch.setattr(kernel,'_boot',lambda:'boot')
    monkeypatch.setattr(kernel,'_mount',lambda path:(1,'0:1'))
    def parent(path):
        fd=os.open(tmp_path,os.O_RDONLY|os.O_DIRECTORY);return fd,os.fstat(fd)
    monkeypatch.setattr(kernel,'_parent',parent)
    monkeypatch.setattr(physical,'read_bounded',lambda path,limit=16384:
        '123 (worker) S '+' '.join(['0']*18+['456']) if path.endswith('/stat') else '0::/other\n')
    with pytest.raises(EngineUnavailable):kernel.capture('a'*64,r.plan,r,123)


def test_replaced_parent_never_counts_as_empty(tmp_path,monkeypatch):
    from tests.agent_executor_linux.test_config import resolved_pair
    from services.agent_executor_linux.physical import digest
    _,pair=resolved_pair();r=pair['cli'];kernel=LinuxCgroups();relative=parent_relative(r.cgroup_parent)
    root=tmp_path/'parent';root.mkdir();(root/'cgroup.events').write_text('populated 0\nfrozen 0\n')
    old=root.stat();w=CgroupWitness('a'*64,digest(r.plan),'boot',1,'0:1',relative,old.st_dev,old.st_ino,123,456,'/member')
    monkeypatch.setattr(kernel,'_boot',lambda:'boot')
    monkeypatch.setattr(kernel,'_mount',lambda path:(1,'0:1'))
    replacement=tmp_path/'replacement';replacement.mkdir();(replacement/'cgroup.events').write_text('populated 0\nfrozen 0\n')
    def parent(path):
        fd=os.open(replacement,os.O_RDONLY|os.O_DIRECTORY);return fd,os.fstat(fd)
    monkeypatch.setattr(kernel,'_parent',parent)
    assert kernel.empty(w,'a'*64,r.plan,r) is False


def test_reader_never_observes_atomic_publish_two_link_window(tmp_path,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    root=tmp_path/'physical';root.mkdir(mode=0o700);store=PhysicalEvidence(root);w=witness()
    linked=threading.Event();release=threading.Event();real=os.link
    def pause(*args,**kwargs):
        result=real(*args,**kwargs);linked.set();assert release.wait(1);return result
    monkeypatch.setattr(os,'link',pause)
    with ThreadPoolExecutor(2) as pool:
        writer=pool.submit(store.retain,w)
        assert linked.wait(1)
        reader=pool.submit(store.load,w.container_id)
        try:
            time.sleep(.01);assert not reader.done()
        finally:release.set()
        writer.result(1)
        assert reader.result(1)==w
