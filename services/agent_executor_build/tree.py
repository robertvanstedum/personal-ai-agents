"""Bounded descriptor-relative task tree access; never follows a worker symlink."""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
import posixpath
import stat
import time
from uuid import uuid4

MAX_FILES=8192
MAX_BYTES=512*1024*1024
MAX_FILE=16*1024*1024
MAX_EDIT=1024*1024
MAX_DEPTH=32

class Refused(ValueError):pass

def need(ok,code='build_tree_refused'):
    if not ok:raise Refused(code)

def parts(path,*,root=False):
    need(type(path) is str and len(path.encode())<=4096,'path_invalid')
    if root and path=='':return ()
    values=tuple(path.split('/'))
    need(0<len(values)<=MAX_DEPTH and all(v not in ('','.','..') and v.lower()!='.git' and not v.startswith('.minimoi-edit-')
        and len(v.encode())<=255 and not any(ord(c)<32 or ord(c)==127 or c in '\\:' for c in v) for v in values),'path_invalid')
    return values

def target(path,value):
    need(type(value) is str and value and not value.startswith('/') and '\\' not in value,'symlink_target')
    combined=posixpath.normpath(posixpath.join(posixpath.dirname(path),value))
    parts(combined);return combined

def stamp(st):return (st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

def sha(raw):return hashlib.sha256(raw).hexdigest()

@dataclass(frozen=True)
class Entry:
    path:str
    mode:int
    content:bytes
    @property
    def sha256(self):return sha(self.content)

class Tree:
    def __init__(self,root,*,identity=None):
        need(type(root) is str and os.path.isabs(root) and os.path.normpath(root)==root)
        self.fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
        try:
            for component in root.strip('/').split('/'):
                nxt=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=self.fd)
                os.close(self.fd);self.fd=nxt
            st=os.fstat(self.fd);self.identity=(st.st_dev,st.st_ino,st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))
            need(identity is None or tuple(identity)==self.identity,'task_root_changed')
            self.device=st.st_dev
        except BaseException:self.close();raise
    def close(self):
        if self.fd is not None:os.close(self.fd);self.fd=None
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
    @contextmanager
    def parent(self,path):
        values=parts(path);fd=os.dup(self.fd)
        try:
            for component in values[:-1]:
                nxt=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                os.close(fd);fd=nxt;need(os.fstat(fd).st_dev==self.device,'cross_device')
            yield fd,values[-1]
        finally:os.close(fd)
    def _read(self,fd,name):
        opened=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=fd)
        try:
            before=os.fstat(opened)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_dev==self.device
                and before.st_size<=MAX_FILE and not before.st_mode&0o7000,'unsafe_entry')
            chunks=[];remaining=MAX_FILE+1
            while remaining:
                data=os.read(opened,min(65536,remaining))
                if not data:break
                chunks.append(data);remaining-=len(data)
            raw=b''.join(chunks)
            need(len(raw)==before.st_size and stamp(before)==stamp(os.fstat(opened)),'entry_changed')
            return raw,stamp(before)
        finally:os.close(opened)
    def read(self,path):
        with self.parent(path) as (fd,name):return self._read(fd,name)[0]
    def edit(self,path,content,expected_sha256):
        need(type(content) is bytes and len(content)<=MAX_EDIT,'edit_bound')
        need(expected_sha256=='absent' or type(expected_sha256) is str and len(expected_sha256)==64,'expected_digest')
        with self.parent(path) as (fd,name):
            try:old,original=self._read(fd,name)
            except FileNotFoundError:old=None;original=None
            need(expected_sha256==('absent' if old is None else sha(old)),'edit_conflict')
            temporary='.minimoi-edit-'+str(uuid4())
            opened=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
            try:
                view=memoryview(content)
                while view:
                    written=os.write(opened,view);need(written>0);view=view[written:]
                os.fchmod(opened,0o755 if original and original[2]&0o111 else 0o644);os.fsync(opened)
                try:current=stamp(os.stat(name,dir_fd=fd,follow_symlinks=False))
                except FileNotFoundError:current=None
                need(current==original,'edit_conflict')
                # Service serializes edits; concurrent repo code is untrusted.
                # Final collection independently checks immutable tree snapshots.
                os.rename(temporary,name,src_dir_fd=fd,dst_dir_fd=fd);os.fsync(fd)
            finally:
                os.close(opened)
                try:os.unlink(temporary,dir_fd=fd)
                except FileNotFoundError:pass
        return sha(content)
    def delete(self,path,expected_sha256):
        with self.parent(path) as (fd,name):
            raw,before=self._read(fd,name);need(sha(raw)==expected_sha256,'edit_conflict')
            need(stamp(os.stat(name,dir_fd=fd,follow_symlinks=False))==before,'edit_conflict')
            os.unlink(name,dir_fd=fd);os.fsync(fd)
    def snapshot(self,*,deadline,symlinks=()):
        allowed=dict(symlinks);found=[];total=0;directories=0
        def walk(fd,prefix,depth):
            nonlocal total,directories
            need(time.monotonic()<deadline and depth<=MAX_DEPTH,'snapshot_bound')
            before=stamp(os.fstat(fd));names=[]
            with os.scandir(fd) as scan:
                for entry in scan:
                    need(time.monotonic()<deadline and len(names)<MAX_FILES,'snapshot_bound');names.append(entry.name)
            names.sort()
            for name in names:
                path=prefix+name;parts(path);need(time.monotonic()<deadline,'snapshot_bound')
                info=os.stat(name,dir_fd=fd,follow_symlinks=False);need(info.st_dev==self.device,'cross_device')
                if stat.S_ISDIR(info.st_mode):
                    directories+=1;need(directories<=MAX_FILES and not info.st_mode&0o7000,'snapshot_bound')
                    child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                    try:
                        need(stamp(os.fstat(child))==stamp(info),'entry_changed');walk(child,path+'/',depth+1)
                    finally:os.close(child)
                elif stat.S_ISLNK(info.st_mode):
                    value=os.readlink(name,dir_fd=fd);target(path,value)
                    need(allowed.get(path)==value and info.st_nlink==1,'undeclared_symlink')
                    need(stamp(info)==stamp(os.stat(name,dir_fd=fd,follow_symlinks=False)),'entry_changed')
                    found.append(Entry(path,0o120000,value.encode()))
                else:
                    raw,checked=self._read(fd,name);need(stamp(info)==checked,'entry_changed')
                    found.append(Entry(path,0o100755 if info.st_mode&0o111 else 0o100644,raw))
                if not stat.S_ISDIR(info.st_mode):
                    total+=len(found[-1].content);need(total<=MAX_BYTES and len(found)<=MAX_FILES,'snapshot_bound')
            need(before==stamp(os.fstat(fd)),'tree_changed')
        walk(self.fd,'',0)
        return tuple(sorted(found,key=lambda e:e.path))
