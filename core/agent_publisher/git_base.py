"""Immutable CURRENT-base-tree content snapshots; never source authorization.

No history traversal, Git subprocess, network, lifecycle controller or grant.
The installer must separately authenticate the pinned reference and source.
"""
from dataclasses import dataclass,asdict
from collections import deque
import hashlib
import os
from pathlib import Path
import re
import unicodedata
from types import MappingProxyType
from .contracts import require
from .retained import encoded
from .git_artifact import object_id,OID,_json
from core.workshop_journal.artifacts import capture_file


@dataclass(frozen=True)
class GitDeltaLimits:
    max_new_objects: int
    max_new_raw_bytes: int
    max_object_bytes: int
    max_result_entries: int
    max_result_path_bytes: int
    max_result_depth: int
    max_tree_walks: int
    max_manifest_bytes: int
    max_base_bytes: int
    max_base_objects: int

    def __post_init__(self):
        ceilings=(8192,32*1024**2,16*1024**2,20000,4096,64,100000,16*1024**2,512*1024**2,20000)
        require(all(type(v) is int and 0<v<=cap for v,cap in zip(asdict(self).values(),ceilings)),'delta_limits')


@dataclass(frozen=True)
class RawGitObject:
    kind: str
    data: bytes

    def __post_init__(self):require(self.kind in ('commit','tree','blob') and type(self.data) is bytes,'delta_raw_object')
    @property
    def oid(self):return object_id(self.kind,self.data)


@dataclass(frozen=True)
class BaseSnapshotRef:
    repository_id: str
    base_commit: str
    snapshot_sha256: str
    tree_oid: str

    def __post_init__(self):
        require(type(self.repository_id) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',self.repository_id)
                and all(type(x) is str and OID.fullmatch(x) for x in (self.base_commit,self.tree_oid))
                and type(self.snapshot_sha256) is str and re.fullmatch('[0-9a-f]{64}',self.snapshot_sha256),'base_reference')


def commit_header(data):
    require(type(data) is bytes and b'\0' not in data and b'\n\n' in data,'delta_commit')
    headers=data.split(b'\n\n',1)[0].splitlines()
    require(headers and re.fullmatch(b'tree [0-9a-f]{40}',headers[0])
            and sum(h.startswith(b'tree ') for h in headers)==1,'delta_commit_tree')
    parents=tuple(h[7:].decode('ascii') for h in headers if h.startswith(b'parent '))
    require(len(parents)<=64 and len(set(parents))==len(parents) and all(OID.fullmatch(p) for p in parents),'delta_commit_parents')
    return headers[0][5:].decode(),parents


def walk_tree(tree_oid,*,read,metadata,limits):
    """Complete current tree with lexical symlink resolution, never host paths."""
    entries={};visited=set();cache={};walks=0;symlinks={}
    def charge():
        nonlocal walks
        walks+=1;require(walks<=limits.max_tree_walks,'delta_walk_budget')
    def get(oid,kind):
        meta=metadata(oid);require(meta is not None and meta['kind']==kind,'delta_missing_object')
        visited.add(oid);return meta
    def visit(oid,parent,depth,active):
        charge();require(depth<=limits.max_result_depth and oid not in active,'delta_tree_bounds')
        get(oid,'tree')
        if oid not in cache:
            raw=read(oid,'tree');offset=0;rows=[];names=set()
            while offset<len(raw):
                charge()
                end=raw.find(b'\0',offset);require(end>=0 and end+21<=len(raw),'delta_tree_object')
                mode,name=raw[offset:end].split(b' ',1);name=name.decode('utf-8');mode=mode.decode('ascii')
                require(mode in ('40000','100644','100755','120000') and name not in ('','.','..')
                        and name.casefold()!='.git' and unicodedata.normalize('NFC',name)==name
                        and not any(ord(c)<32 or ord(c)==127 or c in '/\\:' for c in name)
                        and len(name.encode())<=255 and name.casefold() not in names,'delta_path')
                names.add(name.casefold());rows.append((mode,name,raw[end+1:end+21].hex()));offset=end+21
                require(len(rows)<=limits.max_result_entries,'delta_entry_bounds')
            require(rows==sorted(rows,key=lambda r:(r[1]+('/' if r[0]=='40000' else '')).encode()),'delta_tree_order');cache[oid]=rows
        for mode,name,child in cache[oid]:
            path=parent+'/'+name if parent else name
            require(len(path.encode())<=limits.max_result_path_bytes and path not in entries and len(entries)<limits.max_result_entries,'delta_entry_bounds')
            entries[path]=(mode,child)
            if mode=='40000':visit(child,path,depth+1,active|{oid})
            else:
                meta=get(child,'blob')
                if mode=='120000':
                    require(0<meta['size']<=limits.max_result_path_bytes,'delta_symlink_size')
                    target=read(child,'blob').decode('utf-8')
                    require(target and not target.startswith('/') and '\0' not in target and '\\' not in target and ':' not in target,'delta_symlink_target')
                    symlinks[path]=target
    visit(tree_oid,'',0,set())
    for path,target in symlinks.items():
        stack=path.split('/')[:-1];todo=deque(target.split('/'));expansions=0
        while todo:
            charge()
            part=todo.popleft()
            if part in ('','.'):continue
            if part=='..':require(bool(stack),'delta_symlink_escape');stack.pop();continue
            stack.append(part);current='/'.join(stack)
            require(len(current.encode())<=limits.max_result_path_bytes and current in entries,'delta_symlink_missing')
            if current in symlinks:
                expansions+=1;require(expansions<=40,'delta_symlink_cycle')
                stack.pop();todo.extendleft(reversed(symlinks[current].split('/')))
            elif todo:require(entries[current][0]=='40000','delta_symlink_not_directory')
        # Empty stack denotes repository root, a legitimate internal target.
    return MappingProxyType(entries),frozenset(visited)


def _root(path):
    p=Path(path);require(p.is_absolute() and p.resolve()==p and p.is_dir(),'base_root')
    s=p.stat();require(s.st_uid==os.geteuid() and not s.st_mode&0o022,'base_root_owner')
    return p,(s.st_dev,s.st_ino)


class BaseSnapshot:
    """Verified content. Only trusted installation may authorize its reference."""
    @classmethod
    def open_verified(cls,*,root,reference,limits):
        require(type(reference) is BaseSnapshotRef and type(limits) is GitDeltaLimits,'base_configuration')
        path,identity=_root(root);raw=capture_file(str(path),'manifest.json',limit=limits.max_manifest_bytes)
        require(hashlib.sha256(raw).hexdigest()==reference.snapshot_sha256,'base_manifest_digest')
        d=_json(raw);require(encoded(d)==raw and type(d) is dict and set(d)=={'schema','repository_id','base_commit','tree_oid','objects'}
            and d['schema']=='minimoi.git-base/1' and (d['repository_id'],d['base_commit'],d['tree_oid'])==
            (reference.repository_id,reference.base_commit,reference.tree_oid),'base_manifest')
        require(type(d['objects']) is list and 0<len(d['objects'])<=limits.max_base_objects,'base_count')
        rows={};total=0
        for row in d['objects']:
            require(type(row) is dict and set(row)=={'oid','kind','size','sha256'} and type(row['oid']) is str and OID.fullmatch(row['oid'])
                    and row['kind'] in ('commit','tree','blob') and type(row['size']) is int and 0<=row['size']<=limits.max_object_bytes
                    and type(row['sha256']) is str and re.fullmatch('[0-9a-f]{64}',row['sha256']) and row['oid'] not in rows,'base_object')
            total+=row['size'];require(total<=limits.max_base_bytes,'base_size');rows[row['oid']]=MappingProxyType(dict(row))
        require([r['oid'] for r in d['objects']]==sorted(rows),'base_object_order')
        obj=cls();obj.root=path;obj.reference=reference;obj.limits=limits;obj._identity=identity;obj._rows=MappingProxyType(rows)
        for oid,row in rows.items():obj.read(oid,row['kind'])  # Streaming one object at a time.
        tree,_=commit_header(obj.read(reference.base_commit,'commit'));require(tree==reference.tree_oid,'base_tree')
        obj.entries,visited=walk_tree(tree,read=obj.read,metadata=obj.metadata,limits=limits)
        require(visited|{reference.base_commit}==set(rows),'base_extra_objects')
        obj.recheck();return obj

    def verify_contents(self,*,limits=None):
        limits=self.limits if limits is None else limits
        require(type(limits) is GitDeltaLimits and len(self._rows)<=limits.max_base_objects
                and sum(row['size'] for row in self._rows.values())<=limits.max_base_bytes
                and all(row['size']<=limits.max_object_bytes for row in self._rows.values()),'base_current_limits')
        raw=capture_file(str(self.root),'manifest.json',limit=limits.max_manifest_bytes)
        require(hashlib.sha256(raw).hexdigest()==self.reference.snapshot_sha256,'base_manifest_changed')
        self.recheck()
        for oid,row in self._rows.items():self.read(oid,row['kind'])
        entries,_=walk_tree(self.reference.tree_oid,read=self.read,metadata=self.metadata,limits=limits)
        self.recheck();return entries

    def metadata(self,oid):return self._rows.get(oid)
    def contains(self,oid,expected_type):return oid in self._rows and self._rows[oid]['kind']==expected_type
    def recheck(self):
        _,identity=_root(self.root);require(identity==self._identity,'base_root_changed')
        raw=capture_file(str(self.root),'manifest.json',limit=self.limits.max_manifest_bytes)
        require(hashlib.sha256(raw).hexdigest()==self.reference.snapshot_sha256,'base_manifest_changed')
    def read(self,oid,expected_type):
        require(self.contains(oid,expected_type),'base_object_missing')
        _,identity=_root(self.root);require(identity==self._identity,'base_root_changed')
        row=self._rows[oid];raw=capture_file(str(self.root),'objects/'+oid,limit=self.limits.max_object_bytes)
        require(len(raw)==row['size'] and hashlib.sha256(raw).hexdigest()==row['sha256'] and object_id(expected_type,raw)==oid,'base_object_changed')
        return raw


def write_base_snapshot(*,root,repository_id,base_commit,objects,limits):
    """Create-only content capture helper; caller authenticates source separately.

    objects is streamed and must contain only current-tree closure, NOT history.
    A failed capture may leave objects; no usable manifest is emitted on failure.
    """
    require(type(base_commit) is RawGitObject and base_commit.kind=='commit' and type(limits) is GitDeltaLimits,'base_capture')
    path,identity=_root(root);require(not (path/'manifest.json').exists(),'base_exists')
    (path/'objects').mkdir(mode=0o700,exist_ok=False);rows={};total=0
    def put(obj):
        nonlocal total
        require(type(obj) is RawGitObject and len(obj.data)<=limits.max_object_bytes and obj.oid not in rows,'base_capture_object')
        require(len(rows)<limits.max_base_objects,'base_count');total+=len(obj.data);require(total<=limits.max_base_bytes,'base_size')
        fd=os.open(path/'objects'/obj.oid,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
        with os.fdopen(fd,'wb') as out:out.write(obj.data);out.flush();os.fsync(out.fileno())
        rows[obj.oid]=dict(oid=obj.oid,kind=obj.kind,size=len(obj.data),sha256=hashlib.sha256(obj.data).hexdigest())
    put(base_commit)
    for obj in objects:put(obj)
    tree,_=commit_header(base_commit.data)
    def read(oid,kind):
        require(oid in rows and rows[oid]['kind']==kind,'base_capture_missing')
        raw=capture_file(str(path),'objects/'+oid,limit=limits.max_object_bytes)
        require(object_id(kind,raw)==oid and hashlib.sha256(raw).hexdigest()==rows[oid]['sha256'],'base_capture_changed');return raw
    _,visited=walk_tree(tree,read=read,metadata=rows.get,limits=limits)
    require(visited|{base_commit.oid}==set(rows),'base_extra_objects')
    d=dict(schema='minimoi.git-base/1',repository_id=repository_id,base_commit=base_commit.oid,tree_oid=tree,objects=[rows[k] for k in sorted(rows)])
    raw=encoded(d);require(len(raw)<=limits.max_manifest_bytes,'base_manifest_size')
    ref=BaseSnapshotRef(repository_id,base_commit.oid,hashlib.sha256(raw).hexdigest(),tree)
    require(_root(path)[1]==identity,'base_root_changed')
    fd=os.open(path/'manifest.json',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as out:out.write(raw);out.flush();os.fsync(out.fileno())
    for directory in (path/'objects',path):
        fd=os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    return ref
