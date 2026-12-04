"""Real FIFO + exec fixture with explicitly synthetic identity observations."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from tests.agent_executor_barrier.fixture import observations
from services.agent_executor_barrier import common,helper
path,marker,role=sys.argv[1:];uid=common.UIDS[role]
common.os=observations(uid);helper.os=SimpleNamespace(**{**vars(os),'geteuid':lambda:uid,'getegid':lambda:uid})
helper.ROOT=path
helper.COMMANDS={role:(sys.executable,'-c',"import os,sys;open(sys.argv[1],'w').write(str(os.getpid()))",marker)}
sys.argv=['synthetic-gated-entrypoint']
raise SystemExit(helper.main(role))
