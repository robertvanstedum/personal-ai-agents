"""Second bounded gate: containers exist, Claude has NOT been invoked yet.

Uses original root-owned FIFO identity checks and one-write semantics. Physical
Store owns release intent/Stop ordering; this in-memory object grants nothing.
"""
import os
import threading
import time
from services.agent_executor_barrier.host import Gate
from services.agent_executor_barrier.common import Handles,UIDS,READY,GO,ACK,need,remaining,read_record,write_once

MAX_PREPARATION_SECONDS=60
ROOT='/run/build-start'

class PreparationGate(Gate):
    """Host end of the CLI build-start FIFOs, anchored before CLI start.

    Opened from the registered build paths (not the first startup gate) and
    held by the engine for the original preparation phase only. A controller
    restart loses it; the second gate is never reopened or re-released.
    """
    @classmethod
    def open(cls,resolved,*,deadline,phase_deadline):
        from .preparation import BuildPaths
        plan=resolved.plan;paths=getattr(resolved,'build',None)
        need(plan['role']=='cli' and plan['command_profile']=='claude-subscription-build-v1'
             and type(paths) is BuildPaths and plan['uid']==UIDS['cli'])
        paths.checked()
        need(time.monotonic()<phase_deadline<=time.monotonic()+MAX_PREPARATION_SECONDS)
        remaining(deadline)
        expected={}
        for key,raw in (('directory',paths.gate_directory_identity),('ready',paths.gate_ready_identity),
                        ('release',paths.gate_release_identity)):
            expected[key]=dict(zip(('device','inode','uid','gid','mode'),raw[:5]),
                               type='directory' if key=='directory' else 'fifo')
        value=cls();value.phase='armed';value.lock=threading.Lock()
        # Initial filesystem opens stay under the caller's short budget; the
        # READY/GO/ACK exchange then uses the clipped preparation deadline.
        value.deadline=min(deadline,phase_deadline)
        value.handles=Handles(paths.gate_directory,UIDS['cli'],expected,True,value.deadline)
        value.deadline=phase_deadline
        return value


def wait():
    """Called after first gate, before any Claude/MCP/repository execution."""
    need(os.geteuid()==UIDS['cli'] and os.getegid()==UIDS['cli'])
    deadline=time.monotonic()+MAX_PREPARATION_SECONDS
    handles=Handles(ROOT,UIDS['cli'],None,False,deadline)
    try:
        handles.validate(deadline);write_once(handles.ready,READY,deadline)
        read_record(handles.release,GO,deadline);handles.validate(deadline)
        write_once(handles.ready,ACK,deadline);remaining(deadline)
    finally:handles.close()
