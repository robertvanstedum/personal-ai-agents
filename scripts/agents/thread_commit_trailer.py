#!/usr/bin/env python3
"""One trailer, ``Work-Thread: T-xxxxxxxx``, on a commit made while the session works for a work thread (specs/mm13-path2.md section 2).

The commit-msg hook (installed by copy, scripts/agents/install_thread_trailer.sh) learns the reference with nothing typed:
  1. ``MINIMOI_THREAD``, set by the connection manager for a session it starts for one thread. When it is set, nothing else is read.
  2. else the marker file ``minimoi-thread.json`` in this worktree's own git folder, never in the tree. The ledger helper (scripts/agent_requests.py) writes
     it at the receipt of a thread's request and removes it when the request closes or the session picks up a request that has no thread.
A marker names the session it was written for and counts for that session only. A process whose tool names no session writes none and is given none, so two
unnamed processes in one worktree never share one. It counts for one day, and only while its request is still open in the ledger, which the hook reads itself:
a cancel written from another worktree ends it too. Where any of this cannot be read, the commit gets no trailer.

The hook never fails a commit: on any doubt it leaves the message as it was. The reference is opaque, so it is safe in a public repository.
Standard library only, no repository imports, Python 3.9.
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time

KEY = "Work-Thread"
ENV = "MINIMOI_THREAD"
MARKER = "minimoi-thread.json"
MARKER_MAX_AGE_S = 24 * 3600
_THREAD = re.compile(r"T-[0-9a-f]{8}")
_PRESENT = re.compile(r"(?im)^" + KEY + r"[ \t]*:")
_SCISSORS = re.compile(r"(?m)^\S+ -{8,} >8 -{8,}$")            # `git commit -v` puts the diff below this line: it is not message
# Git is replaying or joining commits other work made. Their messages are not this session's to label.
_NOT_OURS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply")


def _git(*args, text=None):
    return subprocess.run(["git", *args], input=text, capture_output=True, text=True, timeout=10, check=True).stdout


def _git_dir():
    return _git("rev-parse", "--absolute-git-dir").strip()


def _session():
    """The agent session this process runs in, or "" when its tool does not say: Claude Code sets the first name for its commands. The installed Codex carries the
    second in its binary (24 December 2026); that it sets it was not observed, and nothing here depends on it."""
    return next((os.environ[k] for k in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID") if os.environ.get(k)), "")


def _valid(ref):
    return isinstance(ref, str) and bool(_THREAD.fullmatch(ref))


def _read(git_dir):
    try:
        with open(os.path.join(git_dir, MARKER), "rb") as fh:
            doc = json.loads(fh.read(4096).decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _remove(git_dir):
    try:
        os.unlink(os.path.join(git_dir, MARKER))
    except FileNotFoundError:
        pass


def mark(ref, request_id, ledger):
    """This session, in this worktree, now works for thread ``ref``, on that request in the ledger folder ``ledger``. With no valid ``ref`` its own earlier marker is
    removed. Nothing is written for a session that has ``MINIMOI_THREAD`` or that its tool does not name. Raises outside a git worktree."""
    session = _session()
    if os.environ.get(ENV) or not session:
        return
    git_dir = _git_dir()
    if not _valid(ref):
        if _read(git_dir).get("session") == session:
            _remove(git_dir)
        return
    path = os.path.join(git_dir, MARKER)
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        json.dump({"thread": ref, "request_id": request_id, "session": session, "ledger": ledger, "at": time.time()}, fh)
    os.replace(tmp, path)


def clear(request_id):
    """That request is closed: later commits here are not for its thread. A marker for another request stays."""
    git_dir = _git_dir()
    if _read(git_dir).get("request_id") == request_id:
        _remove(git_dir)


def _still_open(ledger, request_id):
    """Whether that request has neither a result nor a cancel. An event log that is missing or damaged is not "open"."""
    if not isinstance(ledger, str) or not os.path.isabs(ledger) or not isinstance(request_id, str) or not re.fullmatch(r"r-[0-9a-f]{20,40}", request_id):
        return False
    try:
        with open(os.path.join(ledger, "requests", request_id, "events.jsonl"), "rb") as fh:
            events = [json.loads(line.decode("utf-8")) for line in fh.read(8 * 1024 * 1024).splitlines()]
    except (OSError, ValueError):
        return False
    return bool(events) and all(isinstance(e, dict) and e.get("kind") not in ("result", "cancel") for e in events)


def current(git_dir):
    """The reference this session's commits carry, or None."""
    given = os.environ.get(ENV)
    if given:
        return given if _valid(given) else None
    doc = _read(git_dir)
    at = doc.get("at")
    fresh = isinstance(at, (int, float)) and 0 <= time.time() - at < MARKER_MAX_AGE_S
    mine = bool(_session()) and doc.get("session") == _session()
    return doc["thread"] if fresh and mine and _valid(doc.get("thread")) and _still_open(doc.get("ledger"), doc.get("request_id")) else None


def commit_msg(path):
    """Add the trailer to the message file, or leave the file exactly as it is."""
    git_dir = _git_dir()
    ref = current(git_dir)
    if ref is None or any(os.path.lexists(os.path.join(git_dir, name)) for name in _NOT_OURS):
        return
    with open(path, encoding="utf-8") as fh:
        message = _SCISSORS.split(fh.read(), maxsplit=1)[0]
    if _PRESENT.search(message) or not _git("stripspace", "--strip-comments", text=message).strip():
        return                                                # an empty message is how a person abandons a commit: it must stay empty
    # "start" keeps the last line last: the repository's commits end with their Co-Authored-By line.
    _git("interpret-trailers", "--in-place", "--no-divider", "--where", "start", "--if-exists", "doNothing", "--if-missing", "add",
         "--trailer", f"{KEY}: {ref}", path)


def main(argv):
    try:
        if len(argv) == 2 and argv[0] == "commit-msg":
            commit_msg(argv[1])
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
