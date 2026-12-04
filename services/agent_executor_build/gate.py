"""Second bounded gate: containers exist, Claude has NOT been invoked yet.

Uses original root-owned FIFO identity checks and one-write semantics. Physical
Store owns release intent/Stop ordering; this in-memory object grants nothing.
"""
import os
import time
from services.agent_executor_barrier.host import Gate
from services.agent_executor_barrier.common import Handles,UIDS,READY,GO,ACK,need,remaining,read_record,write_once

MAX_PREPARATION_SECONDS=60
ROOT='/run/build-start'

class PreparationGate(Gate):
    @classmethod
    def open(cls,resolved,*,deadline,phase_deadline):
        need(resolved.plan['role']=='cli' and resolved.plan['command_profile']=='claude-subscription-build-v1')
        need(time.monotonic()<phase_deadline<=time.monotonic()+MAX_PREPARATION_SECONDS)
        # Initial filesystem opens stay under the existing short caller budget.
        value=super().open(resolved,deadline=deadline)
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
