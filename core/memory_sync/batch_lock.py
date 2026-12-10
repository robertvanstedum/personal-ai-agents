"""The wait for the Mac's shared ``vault-batch.lock`` (#848).

``vault-sync``, ``vault-mc-pull`` and ``vault-cos-pull`` each run every 2 h, and launchd starts them together after a login, a wake or an
install. Only one may work at a time. Without a wait the other two gave up until the next round, so about a third of the Chief of Staff
pulls were skipped. Now each waits its turn, up to ``WAIT_S``, and only then reports ``busy``.
"""
from __future__ import annotations

import fcntl
import time

WAIT_S = 600                                    # the scheduled jobs; a normal run takes under a minute
POLL_S = 2


def acquire(fd: int, wait_s: float = 0, *, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Take the exclusive lock on ``fd``, trying for up to ``wait_s`` seconds (0: once). False: another job still holds it."""
    end = clock() + wait_s
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if clock() >= end:
                return False
            sleep(POLL_S)
