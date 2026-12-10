"""Copy exact retained base into an empty private task tree INSIDE tracked tools.

No repair/retry, repository execution, archive extraction, Git history or host
process launch. The parent engine owns Stop/cgroup proof and original deadline.
"""
from dataclasses import dataclass
import hashlib
import json
import os
import stat
import time
from .tree import Tree,Entry,MAX_FILES,MAX_BYTES,MAX_FILE,parts,target,need,sha
from .git_tree import objects,oid

MAX_MANIFEST=4*1024*1024

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def parse(raw):
    def unique(values):
        result={}
        for key,value in values:need(key not in result);result[key]=value
        return result
    need(type(raw) is bytes and len(raw)<=MAX_MANIFEST)
    return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:need(False))

@dataclass(frozen=True)
class BaseManifest:
    commit:str
    tree_oid:str
    entries:tuple
    @classmethod
    def from_entries(cls,commit,entries):
        need(type(commit) is str and len(commit)==40 and all(c in '0123456789abcdef' for c in commit))
        tree,_=objects(entries)
        fields=tuple((e.path,e.mode,len(e.content),sha(e.content),oid('blob',e.content)) for e in entries)
        return cls(commit,tree,tuple(sorted(fields)))
    def encode(self):
        raw=canonical({'schema':'minimoi.build-base/1','commit':self.commit,'tree_oid':self.tree_oid,'entries':self.entries})
        need(len(raw)<=MAX_MANIFEST);return raw
    @classmethod
    def decode(cls,raw):
        doc=parse(raw);need(type(doc) is dict and set(doc)=={'schema','commit','tree_oid','entries'}
            and doc['schema']=='minimoi.build-base/1' and type(doc['entries']) is list and len(doc['entries'])<=MAX_FILES)
        for value in (doc['commit'],doc['tree_oid']):need(type(value) is str and len(value)==40 and all(c in '0123456789abcdef' for c in value))
        rows=[];total=0
        for row in doc['entries']:
            need(type(row) is list and len(row)==5);path,mode,size,digest,blob=row;parts(path)
            need(type(mode) is int and mode in (0o100644,0o100755,0o120000) and type(size) is int and 0<=size<=MAX_FILE)
            for value,length in ((digest,64),(blob,40)):need(type(value) is str and len(value)==length and all(c in '0123456789abcdef' for c in value))
            total+=size;need(total<=MAX_BYTES);rows.append(tuple(row))
        need(rows==sorted(rows) and len({row[0] for row in rows})==len(rows))
        result=cls(doc['commit'],doc['tree_oid'],tuple(rows));need(result.encode()==raw,'manifest_not_canonical');return result
    @property
    def digest(self):return sha(self.encode())
    def check(self,entries):
        need(BaseManifest.from_entries(self.commit,entries)==self,'base_tree_changed')


def copy(source,destination,manifest,*,deadline,symlinks):
    """Only fixed copier calls this before MCP/repository-code execution.

    Source caller must verify readonly admitted mount+manifest; this function
    independently checks every source byte and full Git tree. No qualification
    or task authority is established by these Python types alone.
    """
    need(type(source) is Tree and type(destination) is Tree and type(manifest) is BaseManifest)
    need(source.identity[:2]!=destination.identity[:2] and time.monotonic()<deadline)
    entries=source.snapshot(deadline=deadline,symlinks=symlinks)
    return _copy_entries(entries,destination,manifest,deadline=deadline,symlinks=symlinks)


def copy_verified_base(base,destination,*,deadline):
    from .base import entries as read_entries
    entries=read_entries(base,deadline=deadline)
    manifest=BaseManifest.from_entries(base.reference.base_commit,entries)
    need(manifest.tree_oid==base.reference.tree_oid,'admitted_base_tree_mismatch')
    links=tuple((e.path,e.content.decode()) for e in entries if e.mode==0o120000)
    return _copy_entries(entries,destination,manifest,deadline=deadline,symlinks=links)


def _copy_entries(entries,destination,manifest,*,deadline,symlinks):
    need(type(destination) is Tree and time.monotonic()<deadline)
    with os.scandir(destination.fd) as scan:need(next(scan,None) is None,'workspace_not_empty')
    manifest.check(entries)
    for entry in entries:
        need(time.monotonic()<deadline,'preparation_deadline')
        values=parts(entry.path);fd=os.dup(destination.fd)
        try:
            for part in values[:-1]:
                try:os.mkdir(part,0o700,dir_fd=fd)
                except FileExistsError:pass
                nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                os.close(fd);fd=nxt;need(os.fstat(fd).st_dev==destination.device)
            if entry.mode==0o120000:
                value=entry.content.decode();target(entry.path,value);os.symlink(value,values[-1],dir_fd=fd)
            else:
                out=os.open(values[-1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
                try:
                    view=memoryview(entry.content)
                    while view:
                        need(time.monotonic()<deadline,'preparation_deadline');n=os.write(out,view);need(n>0);view=view[n:]
                    os.fchmod(out,0o755 if entry.mode==0o100755 else 0o644);os.fsync(out)
                finally:os.close(out)
            os.fsync(fd)
        finally:os.close(fd)
    os.fsync(destination.fd)
    del entries
    result=destination.snapshot(deadline=deadline,symlinks=symlinks);manifest.check(result)
    return manifest.tree_oid
