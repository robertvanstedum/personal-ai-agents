"""Ending the process of a session started for one request, and checking that it has ended (specs/mm13-path2.md section 6).

A signal that was sent is not a process that has stopped. ``stop_child`` says ``stopped`` only when the process, its process group and every descendant seen
before the stop are gone; anything else is ``unverified``, and the connection then starts nothing new. The group signals are the delegation runner's own
(core/mc_delegation_runner/runner.py). A process is recognised by its id AND its start time, so a reused id is never signalled and never waited for.
"""
from __future__ import annotations

import glob
import os
import signal
import subprocess
import time

from core.mc_delegation_runner.runner import _group_alive, _identity, _kill_group

GRACE_S = 5.0


def identity(pid: int | None) -> str | None:
    """The process's group and start time, or None when it is gone or cannot be read."""
    return _identity(pid) if pid else None


def _table() -> dict[int, tuple[int, str]] | None:
    """{pid: (parent, start time)} of every live process (a zombie has ended), or None when it cannot be read."""
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid=,stat=,lstart="], capture_output=True, text=True, timeout=5, env={"PATH": "/bin:/usr/bin", "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    rows = {}
    for line in out.stdout.splitlines():
        cells = line.split(None, 3)
        if len(cells) == 4 and not cells[2].startswith("Z"):
            rows[int(cells[0])] = (int(cells[1]), " ".join(cells[3].split()))
    return rows


def _descendants(pid: int) -> dict[int, str] | None:
    """{pid: start time} of everything below ``pid``, including a child that left the process group."""
    rows = _table()
    if rows is None:
        return None
    found, edge = {}, {pid}
    while edge:
        edge = {p for p, (parent, _) in rows.items() if parent in edge and p not in found}
        found.update({p: rows[p][1] for p in edge})
    return found


def _left(seen: dict[int, str]) -> list[int] | None:
    rows = _table()
    return None if rows is None else [p for p, start in seen.items() if p in rows and rows[p][1] == start]


def _finish(seen: dict[int, str] | None, grace: float) -> bool:
    """Whether every descendant seen before the stop is gone; one that outlived its group is ended first."""
    if seen is None:
        return False
    deadline = time.monotonic() + grace
    left = _left(seen)
    for pid in left or ():
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    while left != [] and time.monotonic() < deadline:
        time.sleep(0.05)
        left = _left(seen)
    return left == []


def stop_child(proc, *, now: bool = False, grace: float = GRACE_S) -> str:
    """End a child this process started in its own process group: ``stopped`` or ``unverified``. Its input is closed first and it gets ``grace`` seconds to save
    and leave by itself, unless ``now``; then its group is ended."""
    if proc is None:
        return "stopped"
    seen = _descendants(proc.pid)
    try:
        proc.stdin.close()
    except (OSError, ValueError, AttributeError):
        pass
    if not now:
        try:
            proc.wait(timeout=grace)
        except subprocess.TimeoutExpired:
            more = _descendants(proc.pid)
            seen = None if more is None or seen is None else {**seen, **more}
    _kill_group(proc.pid, grace, proc)
    return "stopped" if _finish(seen, grace) and proc.poll() is not None and not _group_alive(proc.pid) else "unverified"


def stop_leftover(pid: int, was: str | None, grace: float = GRACE_S) -> str:
    """End a session process an earlier manager left running, found by its recorded id and identity. ``unverified`` when that process may still be there but
    cannot be told apart from another."""
    have = identity(pid)
    if have is None:
        rows = _table()
        return "unverified" if rows is None or pid in rows else "stopped"
    if was is None:
        return "unverified"
    if have != was:                                            # the id belongs to another process now: the old one is gone
        return "stopped"
    seen = _descendants(pid)
    _kill_group(pid, grace)
    if seen is not None:
        seen[pid] = " ".join(was.split()[1:])
    return "stopped" if _finish(seen, grace) and not _group_alive(pid) else "unverified"


def newest_size(pattern: str) -> int | None:
    """Bytes of the newest saved-session file ``pattern`` (under the home folder) names, or None when there is none."""
    sizes = []
    for path in glob.glob(os.path.expanduser(pattern)):
        try:
            st = os.stat(path)
            sizes.append((st.st_mtime, st.st_size))
        except OSError:
            pass
    return max(sizes)[1] if sizes else None
