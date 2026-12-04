"""Explicit fake-daemon fixture only. Never an installation composition."""
from pathlib import Path
import os
import signal
import sys
import threading
import time
from tests.agent_executor_streams.test_streams import FakeAuthority,FakeAttach,TOOLS,CLI,frame
from services.agent_executor_streams import rpc
from services.agent_executor_streams.journal import Journal
from services.agent_executor_streams.service import Service
root=Path(sys.argv[1]);state=root/'state';state.mkdir(mode=0o700,exist_ok=True)
# Native macOS fixture peer adapter, not production SO_PEERCRED proof.
rpc.peer=lambda sock:(os.getpid(),os.getuid(),os.getgid())
auth=FakeAuthority(root);attach=FakeAttach();journal=Journal(str(state),'boot')
service=Service(authority=auth,attach=attach,journal=journal,boot='boot');server=rpc.Server(service,str(root/'control.sock'),os.getuid())
def feed():
    while not server.stop.is_set():
        if TOOLS in attach.peers and (root/'finish').exists():
            attach.peers[TOOLS].sendall(frame(2,b'captured after controller exit'));attach.peers[TOOLS].shutdown(1);return
        time.sleep(.01)
threading.Thread(target=feed,daemon=True).start()
signal.signal(signal.SIGTERM,lambda *_:server.close())
try:server.serve()
finally:server.drain();service.close()
