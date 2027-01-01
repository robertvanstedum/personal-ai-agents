"""Files that are read again and again: their bytes are kept until the file changes.

Before each answer of a partner the portal reads every request, saved action and send card, several times over: about
4,000 files per turn on staging on 31 December 2026, nearly all unchanged for days. Opening them took more of a busy
two-processor host than everything else in that step. Here an unchanged file costs one ``stat``.

What makes it safe to trust:

* a file counts as unchanged only when its device, inode, size, change time and modification time are all the same;
* a file touched in the last ``FRESH_S`` seconds is never kept, so two writes inside one tick of the file system's
  clock are never mistaken for one;
* bytes are kept and never parsed objects, so no reader can change what another one gets;
* a failed read is not kept and raises what a plain read raises.

Each process has its own. At most ``KEPT_BYTES``; what was read longest ago goes first.
"""
from __future__ import annotations

import errno
import os
import stat
import threading
import time
from collections import OrderedDict

FRESH_S = 2.0
KEPT_BYTES = 24 * 1024 * 1024
FILE_BYTES = 256 * 1024             # a larger file is read each time

_lock = threading.Lock()
_kept: OrderedDict = OrderedDict()  # path -> (signature, bytes)
_size = 0


def _signature(st) -> tuple:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def read(path, *, limit: int | None = None, links: bool = True) -> bytes:
    """The file's bytes (at most ``limit``), as ``open(path, "rb").read(limit)`` gives them now. ``links=False`` refuses a
    symbolic link in the last part of the path with ELOOP."""
    path = os.fspath(path)
    st = os.stat(path) if links else os.lstat(path)
    if not links and stat.S_ISLNK(st.st_mode):
        raise OSError(errno.ELOOP, "a link is not read", path)
    signature = _signature(st)
    with _lock:
        have = _kept.get(path)
        if have and have[0] == signature:
            _kept.move_to_end(path)
            return have[1][:limit]
    with open(path, "rb", opener=None if links else _no_link) as fh:
        opened = os.fstat(fh.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_size > FILE_BYTES:
            return fh.read(-1 if limit is None else limit)
        data = fh.read()
        after = os.fstat(fh.fileno())
    settled = time.time() - max(after.st_mtime, after.st_ctime) > FRESH_S
    if settled and _signature(opened) == _signature(after) and len(data) == after.st_size:
        _keep(path, _signature(after), data)
    return data[:limit]


def _no_link(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))


def _keep(path, signature, data) -> None:
    global _size
    with _lock:
        old = _kept.pop(path, None)
        _size += len(data) - (len(old[1]) if old else 0)
        _kept[path] = (signature, data)
        while _size > KEPT_BYTES:
            _, (_, gone) = _kept.popitem(last=False)
            _size -= len(gone)
