"""Portable synthetic root/GID/readonly observation adapter; never production."""
import os
from pathlib import Path
import stat
from types import SimpleNamespace
from services.agent_executor_barrier import common

def observations(uid):
    def rewrite(st):
        return SimpleNamespace(st_dev=st.st_dev,st_ino=st.st_ino,st_uid=0,
            st_gid=0 if stat.S_ISDIR(st.st_mode) else uid,st_mode=st.st_mode,st_nlink=st.st_nlink)
    return SimpleNamespace(**{**vars(os),
        'fstat':lambda fd:rewrite(os.fstat(fd)),
        'stat':lambda *args,**kwargs:rewrite(os.stat(*args,**kwargs)),
        'fstatvfs':lambda fd:SimpleNamespace(f_flag=os.ST_RDONLY)})

def resolved(path,role='tools'):
    uid=common.UIDS[role]
    def values(name):
        st=common.os.stat(path if name=='directory' else path/(name+'.fifo'))
        result=(st.st_dev,st.st_ino,st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))
        return result if name=='directory' else result+(st.st_nlink,)
    return SimpleNamespace(plan={'role':role,'uid':uid},gate_directory=str(path),
        gate_directory_identity=values('directory'),gate_ready_identity=values('ready'),gate_release_identity=values('release'))

def create(path):
    path.mkdir(mode=0o755)
    for name,mode in (('ready',0o620),('release',0o640)):
        os.mkfifo(path/(name+'.fifo'),mode);os.chmod(path/(name+'.fifo'),mode)
