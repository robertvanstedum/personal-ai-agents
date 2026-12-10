"""Shared-host mutation/takeover exclusion; never unlink a live lock file.

Required for file-backed duties. PostgreSQL owns generation/expiry; this lock
prevents a paused former writer from writing AFTER a successor took ownership,
even if PostgreSQL closed the former writer's idle connection. All contenders
must use the same private local filesystem, retained across process restarts.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import stat
import time


@contextmanager
def file_lock(path, timeout_s, *, create=True):
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError('unsafe mutation gate')
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError('local mutation gate busy')
                time.sleep(min(.01, max(0, deadline - time.monotonic())))
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def gate_path(root, key):
    directory = Path(root)
    if not directory.is_absolute() or directory.resolve(strict=True) != directory:
        raise ValueError('mutation gate requires an existing canonical absolute directory')
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise ValueError('mutation gate directory must be owner-controlled')
    name = hashlib.sha256('\0'.join(key).encode()).hexdigest()
    return str(directory / (name + '.lock'))
