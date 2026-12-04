"""Fixed tools-container preparation: copy, verify, readiness, then serve.

Runs only after the original startup gate GO. It reads no MCP input and runs no
repository code until the base copy is verified and the readiness spool is
written once. Import roots are the retained image (/app), never /workspace.
A failed or partial copy is left as it is and never repaired or retried.
"""
import os
import stat
import sys
import time
from .tree import Tree,need
from .materialize import BaseManifest,canonical,copy,parse
from .preparation import emit_ready,MAX_READY
from .tests_runner import TestCommand,Tests,container_only
from .tools import Tools

CONFIG='/run/build-config'
BASE='/run/build-base'
WORKSPACE='/workspace'
SPOOL='/run/build/ready.json'
MAX_CONFIG=1024*1024
MAX_MANIFEST=4*1024*1024
MAX_PREPARATION_SECONDS=60
CONFIG_OWNER=0


def open_tree(root,*,identity=None):
    return Tree(root,identity=identity)


def read_fixed(directory,name,limit):
    """Root-owned readonly retained file; no symlink, no second link."""
    from services.agent_executor_barrier.common import open_directory
    root=open_directory(directory)
    try:
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=root)
        try:
            before=os.fstat(fd)
            need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_uid==CONFIG_OWNER
                 and not before.st_mode&0o222 and before.st_size<=limit,'build_config_invalid')
            chunks=[];total=0
            while True:
                chunk=os.read(fd,min(65536,limit+1-total))
                if not chunk:break
                total+=len(chunk);need(total<=limit,'build_config_invalid');chunks.append(chunk)
            raw=b''.join(chunks)
            after=os.fstat(fd);need(len(raw)==before.st_size and (before.st_ino,before.st_mtime_ns)==(after.st_ino,after.st_mtime_ns))
            return raw
        finally:os.close(fd)
    finally:os.close(root)


def configuration(raw,manifest_raw):
    import hashlib
    doc=parse(raw);need(type(doc) is dict and canonical(doc)==raw,'build_config_invalid')
    need(set(doc)=={'schema','ready','ready_identity','manifest_sha256','symlinks','tests'}
         and doc['schema']=='minimoi.build-config/1','build_config_invalid')
    ready=doc['ready'];need(type(ready) is dict and ready.get('schema')=='minimoi.build-ready/1'
                            and len(canonical(ready))<=MAX_READY,'build_config_invalid')
    need(hashlib.sha256(manifest_raw).hexdigest()==doc['manifest_sha256']==ready['manifest_sha256'],'build_manifest_changed')
    manifest=BaseManifest.decode(manifest_raw)
    need((manifest.commit,manifest.tree_oid)==(ready['base_commit'],ready['tree_oid']),'build_manifest_changed')
    need(type(doc['ready_identity']) is list and len(doc['ready_identity'])==6,'build_config_invalid')
    need(type(doc['symlinks']) is list and len(doc['symlinks'])<=256
         and all(type(x) is list and len(x)==2 and all(type(v) is str for v in x) for x in doc['symlinks']),'build_config_invalid')
    links=tuple((path,value) for path,value in doc['symlinks'])
    need(type(doc['tests']) is list,'build_config_invalid')
    tests=tuple(TestCommand(name,tuple(paths),timeout) for name,paths,timeout in doc['tests'])
    return doc,manifest,links,tests


def prepare(*,deadline):
    """Exactly one copy into the empty workspace, then one readiness write."""
    doc,manifest,links,tests=configuration(read_fixed(CONFIG,'build.json',MAX_CONFIG),
                                           read_fixed(CONFIG,'manifest.json',MAX_MANIFEST))
    identity=tuple(doc['ready']['workspace_identity'])
    with open_tree(BASE) as source,open_tree(WORKSPACE,identity=identity) as destination:
        need(copy(source,destination,manifest,deadline=deadline,symlinks=links)==manifest.tree_oid,'build_copy_mismatch')
    need(time.monotonic()<deadline,'preparation_deadline')
    emit_ready(doc,workspace=WORKSPACE,spool=SPOOL)
    return Tools(open_tree(WORKSPACE,identity=identity),Tests(tests))


def main():
    if len(sys.argv)!=1:return 2
    deadline=time.monotonic()+MAX_PREPARATION_SECONDS
    try:
        container_only()
        tools=prepare(deadline=deadline)
    except (OSError,ValueError,RuntimeError,UnicodeError):
        # Fixed vocabulary; partial workspace stays for the original allocation.
        print('build preparation unavailable',file=sys.stderr);return 1
    from .server import serve
    try:serve(tools)
    finally:tools.tests.close()
    return 0
