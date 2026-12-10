"""Run under an independently supervised process, never a controller thread."""
import os
import time
from datetime import datetime,timezone
from pathlib import Path
from uuid import UUID


class LinuxClock:
    def __init__(self):
        # Kernel boot identity, not a process UUID or a caller-supplied request field.
        self.boot_id=str(UUID(Path('/proc/sys/kernel/random/boot_id').read_text().strip()))
    def now(self):return datetime.now(timezone.utc)
    def monotonic_ns(self):return time.monotonic_ns()


def run(operator,stop):
    """Trusted in-process composition inside a separately supervised daemon.

    Missing engine/qualification transport is not substituted by this loop.
    A supervisor must restart this daemon; stale heartbeat blocks new starts.
    """
    try:
        while not stop.is_set():
            try:operator.watchdog_once()
            except Exception:pass # never invent stopped/complete on engine failure
            stop.wait(.1)
    finally:
        for row in operator.store.active():
            try:operator.terminate(operator.c.LaunchIntent(**row['intent']),'shutdown')
            except Exception:pass
