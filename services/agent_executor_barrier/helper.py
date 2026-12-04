"""Pinned PID1 FIFO helper. No workload import/exec before positive GO."""
import os
import sys
import time
from .common import Handles,ROOT,UIDS,READY,GO,ACK,CAP,need,remaining,read_record,write_once

COMMANDS={
    'cli':('/opt/executor-tools/cli-entrypoint',),
    'tools':('/usr/local/bin/python3','-P','-m','services.agent_executor_tools','--checkout','/checkout'),
}
COMMON_ENV={'PATH':'/opt/claude:/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8',
            'HOME':'/work','PYTHONSAFEPATH':'1','PYTHONDONTWRITEBYTECODE':'1'}

def wait(role):
    deadline=time.monotonic()+CAP;need(role in UIDS and os.geteuid()==UIDS[role] and os.getegid()==UIDS[role])
    handles=Handles(ROOT,UIDS[role],None,False,deadline)
    try:
        handles.validate(deadline);write_once(handles.ready,READY,deadline)
        read_record(handles.release,GO,deadline);handles.validate(deadline)
        write_once(handles.ready,ACK,deadline);remaining(deadline)
    finally:handles.close()
    return deadline

def main(role):
    if len(sys.argv)!=1:return 2
    try:
        deadline=wait(role)
        environment=dict(COMMON_ENV)
        if role=='tools':environment['PYTHONPATH']='/app'
        command=COMMANDS[role]
        remaining(deadline)
        os.execve(command[0],list(command),environment)
    except (OSError,ValueError,RuntimeError):
        print('startup gate unavailable',file=sys.stderr);return 1
