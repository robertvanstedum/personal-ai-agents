"""Physical preparation bindings and once-filled readiness spool, not authority."""
from dataclasses import dataclass
import hashlib
import json
import os
import stat
from .tree import need
from .materialize import canonical,parse

MAX_READY=4096

def identity(st):return (st.st_dev,st.st_ino,st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))

@dataclass(frozen=True)
class BuildPaths:
    workspace:str
    workspace_identity:tuple
    control:str
    control_identity:tuple
    ready_identity:tuple
    configuration_sha256:str
    expected_ready_json:str
    base_snapshot:str
    base_tree:str
    config_directory:str
    gate_directory:str
    gate_directory_identity:tuple
    gate_ready_identity:tuple
    gate_release_identity:tuple
    def expected(self):
        raw=self.expected_ready_json.encode();need(len(raw)<=MAX_READY)
        doc=parse(raw);need(canonical(doc)==raw and doc.get('schema')=='minimoi.build-ready/1')
        return doc
    def checked(self):
        paths=(self.workspace,self.control,self.base_snapshot,self.base_tree,self.config_directory,self.gate_directory)
        for path in paths:
            need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path and path!='/')
        need(len(set(paths))==len(paths) and not any(a.startswith(b+'/') for a in paths for b in paths if a!=b))
        need(type(self.configuration_sha256) is str and len(self.configuration_sha256)==64)
        for value,length,gid,mode in ((self.gate_directory_identity,5,0,0o755),(self.gate_ready_identity,6,65531,0o620),
                                       (self.gate_release_identity,6,65531,0o640)):
            need(type(value) is tuple and len(value)==length and all(type(n) is int and n>=0 for n in value)
                 and value[1]>0 and value[2:5]==(0,gid,mode) and (length==5 or value[5]==1))
        need(len(self.workspace_identity)==5 and self.workspace_identity[2:]==(65532,65532,0o700))
        need(len(self.control_identity)==5 and self.control_identity[2:]==(0,0,0o755))
        need(len(self.ready_identity)==6 and self.ready_identity[2:]==(65532,65532,0o600,1))
        self.expected();return self


def ready(paths):
    """Fresh bounded read; empty/in-progress spool is not a positive receipt."""
    need(type(paths) is BuildPaths);paths.checked()
    from services.agent_executor_barrier.common import open_directory
    root=open_directory(paths.control)
    try:
        need(identity(os.fstat(root))==paths.control_identity,'build_control_changed')
        fd=os.open('ready.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=root)
        try:
            before=os.fstat(fd);need(stat.S_ISREG(before.st_mode) and (*identity(before),before.st_nlink)==paths.ready_identity)
            need(before.st_size<=MAX_READY)
            raw=os.read(fd,MAX_READY+1);after=os.fstat(fd)
            if (before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_size,after.st_mtime_ns,after.st_ctime_ns):return None
            if not raw:return None
            need(len(raw)==before.st_size and raw==paths.expected_ready_json.encode(),'build_readiness_mismatch')
            return hashlib.sha256(raw).hexdigest()
        finally:os.close(fd)
    finally:os.close(root)


def emit_ready(configuration,*,workspace='/workspace',spool='/run/build/ready.json'):
    """Fixed copier only, before MCP or repo execution. Exactly one write."""
    need(type(configuration) is dict and type(configuration['ready']) is dict)
    data=canonical(configuration['ready']);need(len(data)<=MAX_READY)
    need(tuple(configuration['ready']['workspace_identity'])==identity(os.stat(workspace,follow_symlinks=False)))
    fd=os.open(spool,os.O_WRONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_size==0 and st.st_nlink==1
                            and (*identity(st),st.st_nlink)==tuple(configuration['ready_identity']))
        need(os.write(fd,data)==len(data),'build_readiness_write');os.fsync(fd)
    finally:os.close(fd)
