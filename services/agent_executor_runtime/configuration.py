"""Private bounded installation configuration; no activation or credentials in repr."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from uuid import UUID

CONFIG='/etc/minimoi/executor-runtime.json'
# The reviewer seat's own controller, watchdog and state on the same host.
REVIEWER_CONFIG='/etc/minimoi/executor-runtime-reviewer.json'
SCHEMA='enrolled-executor-runtime/1'
OPERATION='delegate.start_research'
TRANSPORT='linux-docker-executor-v1'
FILES={'host','authority','profile','executor_mappings','host_inventory','qualifications',
       'policy','policy_authority','task_bindings','streams'}

class RuntimeRefused(ValueError):pass

def need(value,code='executor_runtime_refused'):
    if not value:raise RuntimeRefused(code)

def directory(path):
    need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path and path!='/')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        # Later Store/Journal constructors reopen by path. Every ancestor must
        # therefore resist rename/replacement by a different principal; checking
        # only the final inode before reopening would be insufficient.
        def trusted(info):
            need(info.st_uid in (0,os.geteuid()) and not info.st_mode&0o022,
                 'runtime_untrusted_path_ancestor')
        trusted(os.fstat(fd))
        for part in path.strip('/').split('/'):
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
            os.close(fd);fd=child;trusted(os.fstat(fd))
        info=os.fstat(fd);need(info.st_uid==os.geteuid())
        return fd
    except BaseException:os.close(fd);raise

def private_bytes(path,*,limit=262144):
    need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path)
    parent=directory(str(Path(path).parent))
    try:fd=os.open(Path(path).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
    finally:os.close(parent)
    try:
        before=os.fstat(fd)
        need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_uid==os.geteuid()
             and stat.S_IMODE(before.st_mode) in (0o400,0o600) and 0<before.st_size<=limit)
        result=bytearray()
        while len(result)<=limit:
            part=os.read(fd,min(65536,limit+1-len(result)))
            if not part:break
            result.extend(part)
        after=os.fstat(fd)
        stamp=lambda st:(st.st_dev,st.st_ino,st.st_nlink,st.st_mode,st.st_uid,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
        need(len(result)==before.st_size and stamp(before)==stamp(after));return bytes(result)
    finally:os.close(fd)

def decode(raw):
    def pairs(values):
        result={}
        for key,value in values:need(key not in result);result[key]=value
        return result
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:need(False))

def reference(value):
    need(type(value) is dict and set(value)=={'path','sha256'})
    need(type(value['sha256']) is str and re.fullmatch('[a-f0-9]{64}',value['sha256']))
    raw=private_bytes(value['path']);need(hashlib.sha256(raw).hexdigest()==value['sha256'],'runtime_configuration_changed')
    return raw

@dataclass(frozen=True,repr=False)
class Configuration:
    document:dict
    contents:dict
    digest:str
    def verify(self):
        for name,ref in self.document['files'].items():need(reference(ref)==self.contents[name],'runtime_configuration_changed')
        j=self.document['journal'];fd=directory(j['path'])
        try:st=os.fstat(fd);need((st.st_dev,st.st_ino)==(j['device'],j['inode']),'canonical_journal_changed')
        finally:os.close(fd)
        # Existing canonical journal required; never instantiate an empty clone.
        fd=directory(str(Path(j['path'])/'journal'));os.close(fd)
        return self
    def json(self,name):return decode(self.contents[name])
    def path(self,name):return self.document['files'][name]['path']

def load(path=CONFIG):
    raw=private_bytes(path,limit=65536);doc=decode(raw)
    need(type(doc) is dict and set(doc)=={'schema','installation','environment','restore_epoch','principal','data_scope',
        'host_id','operator_id','database_dsn_file','journal','files','operation','transport_ref','output_limit_bytes','clock_bound_s'})
    need(doc['schema']==SCHEMA and doc['environment']=='dev' and doc['operation']==OPERATION and doc['transport_ref']==TRANSPORT)
    need(type(doc['restore_epoch']) is str and str(UUID(doc['restore_epoch']))==doc['restore_epoch'])
    need(type(doc['installation']) is str and 0<len(doc['installation'])<=200 and doc['installation'].strip()==doc['installation'])
    for name in ('principal','data_scope','host_id','operator_id'):
        need(type(doc[name]) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,128}',doc[name]))
    need(type(doc['output_limit_bytes']) is int and 1<=doc['output_limit_bytes']<=2*1024*1024)
    need(type(doc['clock_bound_s']) in (float,int) and 0<=doc['clock_bound_s']<=1)
    need(type(doc['files']) is dict and set(doc['files'])==FILES)
    j=doc['journal'];need(type(j) is dict and set(j)=={'path','device','inode'}
        and type(j['device']) is int and j['device']>=0 and type(j['inode']) is int and j['inode']>0)
    need(type(doc['database_dsn_file']) is str and os.path.isabs(doc['database_dsn_file']))
    result=Configuration(doc,{name:reference(ref) for name,ref in doc['files'].items()},hashlib.sha256(raw).hexdigest())
    return result.verify()
