"""Retained build command after original PID/cgroup startup gate."""
import os
import sys
from services.agent_executor_barrier.helper import wait,COMMON_ENV
from services.agent_executor_barrier.common import remaining

COMMANDS={'cli':('/opt/executor-tools/build-cli-entrypoint',),
          'tools':('/usr/local/bin/python3','-P','-m','services.agent_executor_build')}


def main(role):
    if len(sys.argv)!=1:return 2
    try:
        deadline=wait(role);command=COMMANDS[role];environment=dict(COMMON_ENV)
        if role=='tools':environment['PYTHONPATH']='/app'
        remaining(deadline);os.execve(command[0],list(command),environment)
    except (OSError,ValueError,RuntimeError):
        print('build startup unavailable',file=sys.stderr);return 1
