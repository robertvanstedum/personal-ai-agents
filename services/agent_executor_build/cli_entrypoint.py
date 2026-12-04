"""After original cgroup capture, wait for copy+authority gate before Claude."""
import os
import sys
from services.agent_executor_relay.entrypoint import read_brief,sealed_stdin,ENV
from .command import CLI_ARGV
from .gate import wait


def main():
    if len(sys.argv)!=1:return 2
    try:
        wait();data=read_brief();sealed_stdin(data)
        os.execve(CLI_ARGV[0],list(CLI_ARGV),dict(ENV))
    except (OSError,ValueError,RuntimeError,AttributeError,UnicodeError):
        print('build CLI unavailable',file=sys.stderr);return 1
