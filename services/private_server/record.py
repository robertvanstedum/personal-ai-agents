"""The record of calls: who asked this server for what, and what happened.

Implements spec v0.1 section 5 point 8 ("each call lands in the record with caller, tool, target and outcome").
One JSON line per call, appended. It holds no process text and no arguments beyond the process name.
"""
import json
import os
import time


class Record:
    """Appends one line per call to a file only this server's owner can read.

    Guarantees: a line is on disk before `write` returns. Refuses nothing itself; it raises OSError when the line
    cannot be written, and the caller of `write` must then not answer (see protocol.Session: no record, no answer).
    """

    def __init__(self, path):
        self._path = path
        # Opened once, append-only: a later line can never overwrite an earlier one.
        self._fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)

    def write(self, *, caller, tool, target, outcome, version=None):
        line = json.dumps({'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'caller': caller, 'tool': tool,
                           'target': target, 'outcome': outcome, 'version': version},
                          sort_keys=True, separators=(',', ':'))
        os.write(self._fd, (line + '\n').encode('utf-8'))
        os.fsync(self._fd)
