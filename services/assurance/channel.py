"""Private Unix-socket channel inside the operator state directory. No TCP port."""

import json
import socket
from pathlib import Path

from .constants import MAX_CHANNEL_BYTES, SOCKET_NAME
from .errors import RejectedInput, WorkerUnavailable


def socket_path(state_dir):
    return Path(state_dir) / SOCKET_NAME


def bind_listener(state_dir):
    path = socket_path(state_dir)
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(16)
    listener.setblocking(False)
    return listener, path


def close_listener(listener, path):
    try:
        listener.close()
    except OSError:
        pass
    try:
        Path(path).unlink()
    except OSError:
        pass


def _recv_line(conn, limit=MAX_CHANNEL_BYTES):
    buf = bytearray()
    while b"\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > limit:
            raise RejectedInput("channel_oversize", "control message exceeds cap")
    if not buf:
        return None
    raw, _, _rest = bytes(buf).partition(b"\n")
    return json.loads(raw.decode("utf-8"))


def send_message(state_dir, message, timeout_s=2.0):
    path = socket_path(state_dir)
    if not path.exists():
        raise WorkerUnavailable("worker_unavailable", "no local worker is listening")
    conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    conn.settimeout(timeout_s)
    try:
        conn.connect(str(path))
        payload = (json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        if len(payload) > MAX_CHANNEL_BYTES:
            raise RejectedInput("channel_oversize", "control message exceeds cap")
        conn.sendall(payload)
        # The newline frames the request. A fast peer can already have closed
        # its socket, so half-closing here can lose an available receipt.
        reply = _recv_line(conn)
        return reply
    except FileNotFoundError as exc:
        raise WorkerUnavailable("worker_unavailable", "no local worker is listening") from exc
    except ConnectionRefusedError as exc:
        raise WorkerUnavailable("worker_unavailable", "no local worker is listening") from exc
    except OSError as exc:
        raise WorkerUnavailable("worker_unavailable", "no local worker is listening") from exc
    finally:
        conn.close()


def handle_connection(conn, handler):
    conn.settimeout(2.0)
    try:
        message = _recv_line(conn)
        if message is None:
            return
        reply = handler(message) or {"ok": True}
        conn.sendall((json.dumps(reply, sort_keys=True) + "\n").encode("utf-8"))
    except Exception as exc:
        try:
            conn.sendall(
                (json.dumps({"ok": False, "error": type(exc).__name__, "message": str(exc)}) + "\n").encode("utf-8")
            )
        except OSError:
            pass
    finally:
        try:
            conn.close()
        except OSError:
            pass
