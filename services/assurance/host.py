"""Staging host for SA39-D1 (INIT-0039 v1.4). No public routes or runtime grants.

Each application sees only its read-only socket directory. The private control
socket, assessment history and mounted credentials stay inside the worker.
"""
import json
import os
from pathlib import Path
import re
import signal
import socketserver
import threading
from contextlib import ExitStack

from .channel import send_message
from .gateway import GatewayJudge
from .standing import Standing
from .worker import Worker


class _Intake(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(2)
        try:
            line = self.rfile.readline(513)
            if len(line)>512 or not line.endswith(b"\n"):
                return
            msg = json.loads(line)
            if (not isinstance(msg, dict) or set(msg) != {"op","request_id"} or
                    msg["op"] not in ("sa_submit","sa_status","sa_result") or
                    not isinstance(msg["request_id"],str) or not re.fullmatch("[a-f0-9]{32}",msg["request_id"])):
                return
            result = send_message(self.server.state, dict(msg,origin=self.server.origin,scenario="SA39-D1"))
            self.wfile.write(json.dumps(result).encode()+b"\n")
        except (OSError, ValueError):
            return


def serve(worker, paths, ready=None):
    """Start restricted listeners only after the private worker owns its lock."""
    thread=threading.Thread(target=worker.serve,daemon=True)
    thread.start()
    if not worker.wait_listening(5):
        raise RuntimeError("assurance worker unavailable")
    try:
        with ExitStack() as stack:
            for role, path in paths.items():
                path=Path(path)
                path.parent.mkdir(parents=True,exist_ok=True)
                if path.is_socket():
                    path.unlink()
                stack.callback(path.unlink,missing_ok=True)
                server=stack.enter_context(socketserver.UnixStreamServer(str(path),_Intake))
                server.origin=role
                server.state=worker.state_dir
                threading.Thread(target=server.serve_forever,daemon=True).start()
                stack.callback(server.shutdown)
            if ready:
                ready.set()
            thread.join()
    finally:
        if thread.is_alive():
            send_message(worker.state_dir,{"op":"shutdown"})
            thread.join(5)


def main():
    """Start only the standby dev service with the dedicated model role and test identity."""
    from .dev_transport import Trial
    if (os.getenv("MINIMOI_ENV"),os.getenv("MINIMOI_ROLE"),os.getenv("MINIMOI_ASSURANCE"))!=("staging","standby","1"):
        raise RuntimeError("assurance dev host disabled")
    if not os.getenv("MINIMOI_GATEWAY_KEY_ASSURANCE_JUDGE") or not Path("/run/uat_token").is_file():
        raise RuntimeError("missing dedicated credentials")
    os.umask(0o077)
    state=Path("/var/lib/assurance")
    lane=Standing(state,Trial,GatewayJudge())
    worker=Worker(state,state/"empty",standing=lane)
    def stop(*_):
        send_message(state,{"op":"shutdown"})
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGINT,stop)
    serve(worker,{role:f"/run/sa-{role.lower()}/owner.sock" for role in ("MC","CoS")})


if __name__=="__main__":
    main()
