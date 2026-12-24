#!/usr/bin/env python3
"""One trailer, ``Work-Thread: T-xxxxxxxx``, on a commit made while the session works for a work thread (specs/mm13-path2.md section 2).

The commit-msg hook (installed by copy, scripts/agents/install_thread_trailer.sh) learns the reference with nothing typed:
  1. ``MINIMOI_THREAD``, for a session started for one thread. When it is set, nothing else is read.
  2. else the marker file ``minimoi-thread.json`` in this worktree's own git folder, never in the tree. The ledger helper (scripts/agent_requests.py) writes
     it at the receipt of a thread's request and removes it when the request closes or the session picks up a request that has no thread.
A marker counts only for the session that wrote it, and for one day: another session in the same worktree, or a request nobody closed, never labels a commit.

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
    """The agent session this process runs in (as scripts/agents/stop.py), or "" when its tool does not say."""
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_SESSION_ID") or ""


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


def mark(ref, request_id):
    """This session, in this worktree, now works for thread ``ref``. With no valid ``ref`` its own earlier marker is removed. Raises outside a git worktree."""
    git_dir = _git_dir()
    if not _valid(ref):
        if _read(git_dir).get("session") == _session():
            _remove(git_dir)
        return
    path = os.path.join(git_dir, MARKER)
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
        json.dump({"thread": ref, "request_id": request_id, "session": _session(), "at": time.time()}, fh)
    os.replace(tmp, path)


def clear(request_id):
    """That request is closed: later commits here are not for its thread. A marker for another request stays."""
    git_dir = _git_dir()
    if _read(git_dir).get("request_id") == request_id:
        _remove(git_dir)


def current(git_dir):
    """The reference this session's commits carry, or None."""
    given = os.environ.get(ENV)
    if given:
        return given if _valid(given) else None
    doc = _read(git_dir)
    at = doc.get("at")
    fresh = isinstance(at, (int, float)) and 0 <= time.time() - at < MARKER_MAX_AGE_S
    return doc["thread"] if fresh and doc.get("session") == _session() and _valid(doc.get("thread")) else None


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
