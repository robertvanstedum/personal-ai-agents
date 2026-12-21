"""The record of calls: who asked this server for what, and what happened.

Implements spec v0.1 section 5 point 8 ("each call lands in the record with caller, tool, target and outcome").
One JSON line per call, appended. It holds no process text and no arguments beyond the name of a process that
exists in the library.
"""
import fcntl
import json
import os
import stat
import time

from .library import Refused


class Record:
    """Appends one line per call to a file only this server's owner can read.

    Guarantees: when `write` returns, the whole line and its newline are on disk, on a line of their own, even if
    an earlier writer died part-way through its line. Several servers may share one file: each line is written
    under a lock, so lines never interleave.
    Refuses (Refused, at start): a file that is not a plain single-linked file, is owned by another account, or
    can be read or written by anyone else. It refuses such a file as it is; it never changes its mode or owner.
    Raises OSError from `write` when the line cannot be completed or made durable. The caller of `write` must
    then not answer (see protocol.Session: no record, no answer).
    A caller must not assume a failed `write` left nothing behind: part of a line may be in the file. The next
    successful line still starts on a line of its own, and a reader must skip a line that does not parse.
    """

    def __init__(self, path):
        # Opened once, append-only: a later line can never overwrite an earlier one. Read access is needed only to
        # look at the last byte (see write). O_NOFOLLOW: a link must not redirect the record somewhere else.
        self._fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        info = os.fstat(self._fd)
        # The creation mode applies to a new file only, so an existing file is checked, not trusted.
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            os.close(self._fd)
            raise Refused('record_not_private')

    def write(self, *, caller, tool, target, outcome, version=None):
        line = json.dumps({'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'caller': caller, 'tool': tool,
                           'target': target, 'outcome': outcome, 'version': version},
                          sort_keys=True, separators=(',', ':'))
        data = (line + '\n').encode('utf-8')
        fcntl.flock(self._fd, fcntl.LOCK_EX)          # one appender at a time across every server sharing the file
        try:
            size = os.fstat(self._fd).st_size
            if size and os.pread(self._fd, 1, size - 1) != b'\n':
                # An earlier write stopped part-way. Start on a fresh line so the broken tail cannot swallow this one.
                data = b'\n' + data
            while data:
                written = os.write(self._fd, data)    # a write may take only part of the line: keep going
                if written <= 0:
                    raise OSError('record write made no progress')
                data = data[written:]
            os.fsync(self._fd)
        finally:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
