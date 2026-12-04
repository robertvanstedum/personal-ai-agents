"""Small private files for phone push (#787): 0600, replaced atomically, under one lock per folder.

Every file here lives in the push folder (``MINIMOI_PUSH_DIR``), which is mounted as a folder, never as a single file:
an atomic replace changes the file's inode, and a single-file bind would keep the old one.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
from pathlib import Path

FILE_MODE = 0o600
DIR_MODE = 0o700
LOCK = ".push.lock"


class FilesUnavailable(RuntimeError):
    """The push folder could not be used. The message is a fixed code, never a path or content."""


class Folder:
    """One push folder: a thread lock plus an fcntl lock file, so request threads and the push thread exclude each
    other and any other process."""

    def __init__(self, root):
        self.root = Path(root) if root else None
        self._thread_lock = threading.RLock()
        self._local = threading.local()

    @contextlib.contextmanager
    def lock(self):
        """Re-entrant within a thread: a nested call never opens a second descriptor (a second flock would wait on
        the first forever)."""
        if self.root is None:
            raise FilesUnavailable("push_dir_unset")
        with self._thread_lock:
            if getattr(self._local, "depth", 0):
                self._local.depth += 1
                try:
                    yield
                finally:
                    self._local.depth -= 1
                return
            try:
                self.root.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
                fd = os.open(self.root / LOCK, os.O_RDWR | os.O_CREAT, FILE_MODE)
            except OSError:
                raise FilesUnavailable("push_dir_unwritable") from None
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                self._local.depth = 1
                try:
                    yield
                finally:
                    self._local.depth = 0
                    fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)

    def read_json(self, name: str):
        """The document, None when the file does not exist. A malformed file is refused, never guessed."""
        if self.root is None:
            raise FilesUnavailable("push_dir_unset")
        try:
            raw = (self.root / name).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError:
            raise FilesUnavailable("push_file_unreadable") from None
        try:
            return json.loads(raw)
        except ValueError:
            raise FilesUnavailable("push_file_malformed") from None

    def write_json(self, name: str, data) -> None:
        """Temp file (0600) + fsync + rename + directory fsync: a crash leaves the old file or the new one."""
        if self.root is None:
            raise FilesUnavailable("push_dir_unset")
        payload = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
        tmp = self.root / f".{name}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, FILE_MODE)
            try:
                os.fchmod(fd, FILE_MODE)              # an old temp file of another mode is never reused as is
                view = memoryview(payload)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, self.root / name)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise FilesUnavailable("push_file_write_failed") from None
        try:
            dfd = os.open(self.root, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass                                       # a filesystem without directory fsync; the rename stands
