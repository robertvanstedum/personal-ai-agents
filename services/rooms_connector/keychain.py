"""A staging connector's two keys, in this Mac's Keychain (specs/mm13-path2.md section 15).

They are made here and never leave here: staging's Records is given only their SHA-256. No value is printed, logged, written
to a file or put on a command line.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time

from services.rooms_worker.clients import Unavailable

MEMBER, WORKER = "member", "worker"          # the agent's own key, and its connector's key for claiming turns
VALUE = re.compile(r"[A-Za-z0-9_-]{43,200}")
NAME = re.compile(r"[a-z0-9_.-]{1,64}")
CACHE_S = 60                                  # a changed key is used within a minute; one lookup a second would be waste


def lookup(service, account, *, run=subprocess.run):
    """The stored value, or None when there is none or the Keychain did not answer (locked, for example)."""
    try:
        done = run(["/usr/bin/security", "find-generic-password", "-s", service, "-a", account, "-w"],
                   capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = (done.stdout or "").strip()
    return value if done.returncode == 0 and VALUE.fullmatch(value) else None


def reader(service, account, *, run=subprocess.run, clock=time.monotonic):
    """What clients.Records takes as its token. A key that cannot be read counts as "Records not reachable", so the connector
    waits and says so once a minute instead of ending."""
    kept = {}

    def read():
        if not kept or clock() - kept["at"] > CACHE_S:
            value = lookup(service, account, run=run)
            if value is None:
                kept.clear()
                raise Unavailable("keychain_item_unavailable")
            kept.update(value=value, at=clock())
        return kept["value"]
    return read


def store(service, account, value, *, run=subprocess.run):
    """Save it and read it back. The value goes to ``security`` on its standard input: a command line can be seen by others."""
    if not (NAME.fullmatch(service) and NAME.fullmatch(account) and VALUE.fullmatch(value)):
        raise ValueError("not a key this module stores")
    run(["/usr/bin/security", "-i"], input=f"add-generic-password -U -s {service} -a {account} -w {value}\n",
        capture_output=True, text=True, timeout=30)
    if lookup(service, account, run=run) != value:
        raise RuntimeError("the Keychain did not keep the key")


def forget(service, account, *, run=subprocess.run):
    run(["/usr/bin/security", "delete-generic-password", "-s", service, "-a", account], capture_output=True, text=True, timeout=15)


def digest(value):
    """What Records keeps of a key (domains/records/platform_access.hashed)."""
    return hashlib.sha256(value.encode()).hexdigest()
