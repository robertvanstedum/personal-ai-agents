"""Offline image proof. Send a fixed replay through each real Unix socket."""
import json
import socket
import time
from pathlib import Path


def ask(path, operation, request_id):
    payload = {"op": "sa011_" + operation, "request_id": request_id}
    if operation == "submit":
        payload.update(origin="ad_hoc", fixture_id="s11c01", due_at=None)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(str(path))
        sock.sendall(json.dumps(payload).encode() + b"\n")
        result = json.loads(sock.makefile("rb").readline(65536))
    assert result["ok"], result
    return result


for role, key in (("mc", "a"), ("cos", "b")):
    path = Path("/run/sa-" + role + "/owner.sock")
    deadline = time.monotonic() + 20
    while not path.is_socket() and time.monotonic() < deadline:
        time.sleep(.2)
    assert path.is_socket()
    first = ask(path, "submit", key * 32)
    assert first["receipt_id"]
    while time.monotonic() < deadline:
        if ask(path, "status", key * 32)["status"] == "completed":
            break
        time.sleep(.25)
    result = ask(path, "result", key * 32)
    assert result["status"] == "completed", result
    assert "evidence_kind=replay" in result["summary"]
    assert first["receipt_id"] == result["receipt_id"]
    print(role, result["receipt_id"], result["status"], "replay")
