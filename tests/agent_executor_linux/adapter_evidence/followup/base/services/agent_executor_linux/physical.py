"""Durable physical identity evidence only; never task/start/result authority."""
from dataclasses import asdict, dataclass
from contextlib import contextmanager
import fcntl
import time
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from uuid import UUID,uuid4

from .config import CID, need
from .docker_api import EngineUnavailable


def digest(plan):
    return 'sha256:'+hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def read_bounded(path,limit=16384):
    with open(path,'rb',buffering=0) as f:
        data=f.read(limit+1)
    need(len(data)<=limit)
    return data.decode('ascii')


def _open_directory(path):
    """Walk every component without following symlinks."""
    need(os.path.isabs(path) and os.path.normpath(path)==path)
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for part in path.strip('/').split('/'):
            need(part not in ('','.','..'))
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
            os.close(fd);fd=child
        return fd
    except BaseException:
        os.close(fd);raise


@dataclass(frozen=True)
class CgroupWitness:
    container_id: str
    plan_digest: str
    boot: str
    mount_id: int
    mount_device: str
    parent_path: str
    parent_dev: int
    parent_ino: int
    pid: int
    start_ticks: int
    member_path: str


class PhysicalEvidence:
    """Private local root, immutable original cgroup witnesses, atomic/fsynced."""
    def __init__(self,root):
        self.root=str(root)
        fd=_open_directory(self.root)
        try:
            st=os.fstat(fd);need(st.st_uid==os.geteuid() and not st.st_mode & 0o077)
        finally:os.close(fd)

    def _fd(self):
        fd=_open_directory(self.root);st=os.fstat(fd)
        if st.st_uid!=os.geteuid() or st.st_mode & 0o077:
            os.close(fd);raise EngineUnavailable('physical_store_refused')
        return fd

    @contextmanager
    def _lock(self,fd,exclusive,deadline):
        lock=os.open('.physical.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600,dir_fd=fd)
        try:
            st=os.fstat(lock);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1
                                  and st.st_uid==os.geteuid() and not st.st_mode & 0o077)
            until=min(time.monotonic()+.1,deadline) if deadline is not None else time.monotonic()+.1
            while True:
                try:
                    fcntl.flock(lock,(fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    need(time.monotonic()<until);time.sleep(min(.001,max(0,until-time.monotonic())))
            try:yield
            finally:fcntl.flock(lock,fcntl.LOCK_UN)
        finally:os.close(lock)

    def _load(self,fd,cid):
        try:raw=os.open(cid+'.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
        except FileNotFoundError:return None
        try:
            st=os.fstat(raw);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid() and not st.st_mode & 0o077)
            data=os.read(raw,16385);need(len(data)<=16384)
            value=CgroupWitness(**json.loads(data));need(value.container_id==cid)
            return value
        finally:os.close(raw)

    def load(self,cid,*,deadline=None):
        need(type(cid) is str and CID.fullmatch(cid));fd=self._fd()
        try:
            with self._lock(fd,False,deadline):return self._load(fd,cid)
        finally:os.close(fd)

    def retain(self,witness,*,deadline=None):
        need(type(witness) is CgroupWitness and CID.fullmatch(witness.container_id))
        data=json.dumps(asdict(witness),sort_keys=True,separators=(',',':')).encode()
        need(len(data)<=16384);fd=self._fd();tmp=None
        try:
            with self._lock(fd,True,deadline):
                previous=self._load(fd,witness.container_id)
                if previous is not None:
                    need(previous==witness);return
                tmp='.'+str(uuid4())+'.tmp'
                out=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
                try:
                    view=memoryview(data)
                    while view:
                        n=os.write(out,view);need(n>0);view=view[n:]
                    os.fsync(out)
                finally:os.close(out)
                # NOREPLACE plus lock: observers cannot see the brief two-link
                # window, and a competing capture cannot replace original proof.
                os.link(tmp,witness.container_id+'.json',src_dir_fd=fd,dst_dir_fd=fd,follow_symlinks=False)
                os.unlink(tmp,dir_fd=fd);tmp=None
                os.fsync(fd)
        finally:
            if tmp is not None:
                try:os.unlink(tmp,dir_fd=fd)
                except FileNotFoundError:pass
            os.close(fd)


def parent_relative(slice_name):
    need(type(slice_name) is str and re.fullmatch(r'minimoi-exec-[a-z0-9-]+\.slice',slice_name))
    pieces=slice_name[:-6].split('-')
    need(all(pieces))
    return '/'+'/'.join('-'.join(pieces[:n])+'.slice' for n in range(1,len(pieces)+1))


class LinuxCgroups:
    """Host-only cgroupv2 proof. No mkdir, cgroup migration, signals or deletion.

    The retained systemd parent must outlive the original Docker child cgroup.
    A parent replaced/removed across boot never counts as empty. A fast exit
    before capture remains unproven; startup gating is required to avoid it.
    """
    root='/sys/fs/cgroup'

    def _boot(self):
        need(sys.platform=='linux')
        return str(UUID(read_bounded('/proc/sys/kernel/random/boot_id',80).strip()))

    def _mount(self,relative):
        lines=read_bounded('/proc/self/mountinfo',1024*1024).splitlines()
        target=self.root+relative;cover=[]
        for line in lines:
            fields=line.split();sep=fields.index('-')
            point=fields[4]
            if target==point or target.startswith(point.rstrip('/')+'/'):
                cover.append((len(point),fields,sep))
        need(bool(cover));_,fields,sep=max(cover,key=lambda x:x[0])
        need(fields[4]==self.root and fields[3]=='/' and fields[sep+1]=='cgroup2')
        return int(fields[0]),fields[2]

    def _parent(self,relative):
        fd=_open_directory(self.root+relative)
        st=os.fstat(fd)
        if st.st_uid!=0 or st.st_mode & 0o022:
            os.close(fd);raise EngineUnavailable('cgroup_parent_refused')
        return fd,st

    def capture(self,container_id,plan,resolved,pid):
        need(type(pid) is int and 0<pid<2**31 and CID.fullmatch(container_id))
        boot=self._boot();relative=parent_relative(resolved.cgroup_parent);mount,dev=self._mount(relative)
        fd,st=self._parent(relative)
        try:
            # Starttime distinguishes a recycled PID; bracket membership read.
            def start_ticks():
                data=read_bounded(f'/proc/{pid}/stat')
                need(data.startswith(str(pid)+' (') and ')' in data)
                return int(data.rsplit(')',1)[1].split()[19])
            before=start_ticks()
            rows=read_bounded(f'/proc/{pid}/cgroup').splitlines()
            need(len(rows)==1 and rows[0].startswith('0::'))
            member=rows[0][3:]
            need(member==relative+'/docker-'+container_id+'.scope')
            need(before==start_ticks() and self._boot()==boot and self._mount(relative)==(mount,dev))
            return CgroupWitness(container_id,digest(plan),boot,mount,dev,relative,st.st_dev,st.st_ino,pid,before,member)
        finally:os.close(fd)

    def empty(self,witness,container_id,plan,resolved):
        if witness is None:return False
        try:
            need(type(witness) is CgroupWitness and witness.container_id==container_id and witness.plan_digest==digest(plan))
            relative=parent_relative(resolved.cgroup_parent)
            need(witness.parent_path==relative and witness.boot==self._boot()
                 and (witness.mount_id,witness.mount_device)==self._mount(relative))
            fd,st=self._parent(relative)
            try:
                need((st.st_dev,st.st_ino)==(witness.parent_dev,witness.parent_ino))
                raw=os.open('cgroup.events',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=fd)
                try:
                    data=os.read(raw,4097);need(len(data)<=4096)
                finally:os.close(raw)
                values={}
                for line in data.decode('ascii').splitlines():
                    key,value=line.split();need(key not in values);values[key]=value
                need(values.get('populated') in ('0','1') and values.get('frozen') in ('0','1'))
                need(self._boot()==witness.boot and self._mount(relative)==(witness.mount_id,witness.mount_device))
                again,now=self._parent(relative)
                try:need((now.st_dev,now.st_ino)==(witness.parent_dev,witness.parent_ino))
                finally:os.close(again)
                return values['populated']=='0' and values['frozen']=='0'
            finally:os.close(fd)
        except (OSError,ValueError,KeyError,EngineUnavailable):
            return False
