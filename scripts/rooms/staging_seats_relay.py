#!/usr/bin/env python3
"""On the staging host: carry one request of a workstation meeting seat to staging's Records, with that seat's own key.

    staging_seats_relay.py <request>        one request, encrypted with the channel key
    staging_seats_relay.py part <id> <n>    the next part of an answer that did not fit in one command's output

scripts/rooms/staging_seats.py puts this file in place and calls it. The keys stay in this folder, readable by root only.
Request and answer are encrypted, because a command and its output are kept in the cloud provider's command history. Only the
routes a seat needs are carried, and a request names the seat; the seat's name chooses the key, never the caller.
Standard library and the openssl program only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from pathlib import Path

HOME = Path(__file__).resolve().parent
RECORDS = "http://127.0.0.1:18881"           # the host's forwarder to Records, the one Grok Build's seat uses
PORTAL = "http://127.0.0.1:5001"             # what a builder may know of the ongoing work (minimoi_portal/guild_ui/meeting_work.py)
WORK = "/api/v1/meeting-work"
SEATS = ("claude-code", "codex")
PART = 20_000                                # a command's output is cut at 24,000 characters
HOLD_S = 7                                   # a claim that finds nothing waits here for a turn, so an idle seat asks seldom
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
# (method, path, whose key). The same list as the portal's production door (records_machine_bridge.ROUTES).
ROUTES = (
    ("GET", r"/api/v1/hosted-teammates", "work"),
    ("POST", r"/api/v1/hosted-teammates/{seat}/reachable", "work"),
    ("POST", r"/api/v1/turns/claim", "work"),
    ("POST", WORK, "work"),
    ("POST", rf"/api/v1/turns/{UUID}/(?:start|heartbeat|fail|cancel-ack|recover|reconciled)", "work"),
    ("POST", rf"/api/v1/rooms/{UUID}/(?:rsvp|events)", "member"),
    ("GET", rf"/api/v1/documents/{UUID}", "member"),
    ("GET", rf"/api/v1/operations/[A-Za-z0-9_.:%-]{{1,300}}\?destination={UUID}", "member"),
)


def whose_key(seat: str, method: str, path: str):
    """'work' or 'member' for a route this seat may use, else None."""
    if seat not in SEATS:
        return None
    return next((key for m, pattern, key in ROUTES if m == method and re.fullmatch(pattern.replace("{seat}", seat), path)), None)


def crypt(data: bytes, key_file, *, open_it: bool = False) -> bytes:
    return subprocess.run(["openssl", "enc", *(["-d"] if open_it else []), "-aes-256-cbc", "-pbkdf2", "-iter", "20000", "-md", "sha256",
                           "-pass", f"file:{key_file}"], input=data, capture_output=True, check=True, timeout=10).stdout


def seal(doc: dict, key_file) -> str:
    return base64.b64encode(crypt(zlib.compress(json.dumps(doc).encode()), key_file)).decode()


def unseal(text: str, key_file) -> dict:
    return json.loads(zlib.decompress(crypt(base64.b64decode(text), key_file, open_it=True)))


def send(req: dict, token: str, opener=urllib.request.urlopen) -> dict:
    headers = {"Accept": "application/json", "Connection": "close", "Authorization": "Bearer " + token}
    if req.get("type"):
        headers["Content-Type"] = req["type"]
    if req.get("key"):
        headers["Idempotency-Key"] = req["key"]
    body = base64.b64decode(req["body"]) if req.get("body") else None
    url = PORTAL + "/internal/meeting/v1/work" if req["path"] == WORK else RECORDS + req["path"]
    try:
        with opener(urllib.request.Request(url, data=body, headers=headers, method=req["method"]), timeout=10) as r:
            status, kind, data = r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        status, kind, data = e.code, e.headers.get("Content-Type"), e.read()
    except OSError as e:
        status, kind, data = 599, None, json.dumps({"error": type(e).__name__}).encode()
    return {"status": status, "type": kind or "application/json", "body": base64.b64encode(data).decode()}


def carry(req: dict, home: Path = HOME, opener=urllib.request.urlopen, clock=time.monotonic, sleep=time.sleep) -> dict:
    whose = whose_key(req.get("seat"), req.get("method"), req.get("path") or "")
    if whose is None:
        return {"status": 403, "type": "application/json", "body": base64.b64encode(b'{"error":"route_refused"}').decode()}
    token = (home / req["seat"] / f"{whose}.token").read_text().strip()
    until = clock() + HOLD_S
    while True:
        out = send(req, token, opener)
        if req["path"] != "/api/v1/turns/claim" or out["status"] != 200 or json.loads(base64.b64decode(out["body"])).get("turn") \
                or clock() >= until:
            return out
        sleep(1)
        req = {**req, "key": str(uuid.uuid4())}           # a new question: the old key would only repeat the old "nothing"


def main(argv: list[str]) -> int:
    key, parts = HOME / "channel.key", HOME / "parts"
    if argv[0] == "part":
        if not re.fullmatch(r"[0-9a-f]{32}", argv[1]):
            return 2
        path, n = parts / argv[1], int(argv[2])
        text = path.read_text()
        print(text[n * PART:(n + 1) * PART])
        if (n + 1) * PART >= len(text):
            path.unlink()
        return 0
    text = seal(carry(unseal(argv[0], key)), key)
    if len(text) <= PART:
        print("whole " + text)
        return 0
    parts.mkdir(mode=0o700, exist_ok=True)
    for old in parts.iterdir():
        if time.time() - old.stat().st_mtime > 600:
            old.unlink(missing_ok=True)
    name = uuid.uuid4().hex
    fd = os.open(parts / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    print(f"parts {name} {-(-len(text) // PART)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
