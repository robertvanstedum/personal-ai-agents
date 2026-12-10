"""Provisional in-container test feedback; NEVER independent quality evidence."""
from dataclasses import dataclass
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
from .tree import parts,need

@dataclass(frozen=True)
class TestCommand:
    name:str
    paths:tuple
    timeout_s:int
    def __post_init__(self):
        need(type(self.name) is str and self.name.isascii() and self.name.replace('-','').isalnum() and len(self.name)<=64)
        need(type(self.paths) is tuple and 0<len(self.paths)<=16 and type(self.timeout_s) is int and 1<=self.timeout_s<=120)
        for path in self.paths:parts(path);need(not path.startswith('-'))


def container_only():
    # Necessary installation checks, NOT a replacement for real OS qualification.
    need(sys.platform=='linux' and os.geteuid()==65532 and os.getegid()==65532,'isolated_build_container_required')
    need(os.statvfs('/').f_flag & os.ST_RDONLY,'readonly_image_required')
    need(os.path.realpath('/workspace')=='/workspace' and os.path.isdir('/workspace'),'build_workspace_required')

class Tests:
    def __init__(self,commands):
        need(type(commands) is tuple and 0<len(commands)<=8 and all(type(c) is TestCommand for c in commands))
        need(len({c.name for c in commands})==len(commands));self.commands={c.name:c for c in commands}
        self.runs={};self.active=None
    def start(self,name):
        container_only();self.tick();need(name in self.commands and self.active is None and len(self.runs)<8,'test_unavailable')
        command=self.commands[name];log=tempfile.TemporaryFile(dir='/tmp')
        env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/tmp','LANG':'C.UTF-8','LC_ALL':'C.UTF-8',
             'PYTHONDONTWRITEBYTECODE':'1','PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1'}
        # Fixed retained wrapper applies kernel file/CPU/address-space limits.
        argv=('/usr/local/bin/python3','-I','/opt/executor-tools/build-test-wrapper',str(command.timeout_s),*command.paths)
        try:process=subprocess.Popen(argv,cwd='/workspace',env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                                     close_fds=True,start_new_session=True)
        except BaseException:log.close();raise
        identifier='test-'+str(len(self.runs)+1)
        self.runs[identifier]={'process':process,'log':log,'until':time.monotonic()+command.timeout_s,
            'timed_out':False,'name':name,'group_stop_attempted':False};self.active=identifier
        return {'run':identifier,'quality_eligible':False}
    def tick(self):
        if self.active is None:return
        run=self.runs[self.active];p=run['process']
        if time.monotonic()>=run['until'] and p.poll() is None:
            run['timed_out']=True;self._stop(run)
        if p.poll() is not None:
            self._stop(run);self.active=None
    def _stop(self,run):
        if run['group_stop_attempted']:return
        run['group_stop_attempted']=True
        try:os.killpg(run['process'].pid,signal.SIGKILL)
        except ProcessLookupError:pass
        # Escaped process groups remain under original tools cgroup. This does
        # NOT assert descendant emptiness; host operator must prove it later.
    def status(self,identifier,offset=0):
        need(type(identifier) is str and identifier in self.runs and type(offset) is int and 0<=offset<=1048576,'test_unknown')
        self.tick();run=self.runs[identifier];fd=run['log'].fileno();st=os.fstat(fd)
        need(st.st_size<=1048576,'test_log_bound');data=os.pread(fd,8192,offset)
        code=run['process'].poll()
        return {'run':identifier,'state':'parent_exited' if code is not None else 'running',
                'exit_code':code,'timed_out':run['timed_out'],'output_limit':st.st_size>=1048576,
                'text':data.decode('utf8','replace'),'next_offset':offset+len(data),'quality_eligible':False,
                'descendants_stopped':False}
    def close(self):
        for run in self.runs.values():
            try:self._stop(run)
            finally:run['log'].close()
