"""Fixed FIFO identities, bounded records and deadline checks; stdlib only."""
import math
import os
import select
import stat
import time

READY=b'READYv1\n'
GO=b'GOv1\n'
ACK=b'ACKv1\n'
CAP=2.0
ROOT='/run/executor-start'
UIDS={'cli':65531,'tools':65532}
KEYS={'device','inode','uid','gid','mode','type'}

class GateUnavailable(RuntimeError):pass

def need(value):
    if not value:raise GateUnavailable('startup_gate_unavailable')

def remaining(deadline):
    need(type(deadline) in (int,float) and math.isfinite(deadline))
    duration=deadline-time.monotonic();need(duration>0);return duration

def stamp(st):
    kind='directory' if stat.S_ISDIR(st.st_mode) else 'fifo' if stat.S_ISFIFO(st.st_mode) else 'invalid'
    return dict(device=st.st_dev,inode=st.st_ino,uid=st.st_uid,gid=st.st_gid,mode=stat.S_IMODE(st.st_mode),type=kind)

def identity(value,kind,uid):
    need(type(value) is dict and set(value)==KEYS)
    need(all(type(value[k]) is int for k in KEYS-{'type'}))
    mode,gid=(0o755,0) if kind=='directory' else (0o620,uid) if kind=='ready' else (0o640,uid)
    need(value['device']>=0 and value['inode']>0 and value['uid']==0 and value['gid']==gid and value['mode']==mode)
    need(value['type']==('directory' if kind=='directory' else 'fifo'))
    return dict(value)

def open_directory(path):
    need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path and path!='/')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        for part in path.strip('/').split('/'):
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd);os.close(fd);fd=child
        return fd
    except BaseException:os.close(fd);raise

def names(fd):
    result=set()
    with os.scandir(fd) as entries:
        for entry in entries:
            result.add(entry.name)
            if len(result)>2:break
    return result

class Handles:
    def __init__(self,path,uid,expected,host,deadline):
        self.directory=self.ready=self.release=None;self.uid=uid;self.original={};self.closed=False
        try:
            remaining(deadline);self.directory=open_directory(path)
            need(names(self.directory)=={'ready.fifo','release.fifo'})
            actual=identity(stamp(os.fstat(self.directory)),'directory',uid)
            if expected is not None:
                need(type(expected) is dict and set(expected)=={'directory','ready','release'})
                expected={k:identity(v,k,uid) for k,v in expected.items()};need(actual==expected['directory'])
            self.original['directory']=actual
            if not host:need(os.fstatvfs(self.directory).f_flag & os.ST_RDONLY)
            # Child release reader exists before READY writer/record. Host
            # anchors both ends before start; no blocking FIFO open permitted.
            for key in ('release','ready'):
                flags=os.O_RDWR if host else os.O_RDONLY if key=='release' else os.O_WRONLY
                fd=os.open(key+'.fifo',flags|os.O_NONBLOCK|os.O_CLOEXEC|os.O_NOFOLLOW,dir_fd=self.directory)
                setattr(self,key,fd);st=os.fstat(fd);need(st.st_nlink==1)
                actual=identity(stamp(st),key,uid)
                need(stamp(os.stat(key+'.fifo',dir_fd=self.directory,follow_symlinks=False))==actual)
                if expected is not None:need(actual==expected[key])
                self.original[key]=actual
                need(os.fpathconf(fd,'PC_PIPE_BUF')>=16)
            remaining(deadline)
        except BaseException:self.close();raise
    def validate(self,deadline):
        remaining(deadline);need(not self.closed)
        need(names(self.directory)=={'ready.fifo','release.fifo'})
        need(stamp(os.fstat(self.directory))==self.original['directory'])
        for key in ('ready','release'):
            st=os.fstat(getattr(self,key));need(st.st_nlink==1 and stamp(st)==self.original[key])
            other=os.stat(key+'.fifo',dir_fd=self.directory,follow_symlinks=False)
            need(other.st_nlink==1 and stamp(other)==self.original[key])
        remaining(deadline)
    def close(self):
        if self.closed:return
        self.closed=True
        for name in ('ready','release','directory'):
            fd=getattr(self,name)
            if fd is not None:
                setattr(self,name,None)
                try:os.close(fd)
                except OSError:pass

def read_record(fd,record,deadline):
    data=bytearray()
    while len(data)<len(record):
        ready,_,_=select.select([fd],[],[],remaining(deadline));remaining(deadline);need(ready)
        try:part=os.read(fd,len(record)-len(data)+1)
        except BlockingIOError:continue
        need(part);data.extend(part);need(record.startswith(data))
    # A second/extra record is not silently retained as the next phase.
    try:extra=os.read(fd,1)
    except BlockingIOError:extra=b''
    need(not extra);remaining(deadline)

def write_once(fd,record,deadline):
    remaining(deadline)
    # Exactly one atomic-sized nonblocking syscall, never a retry loop.
    need(os.write(fd,record)==len(record))
