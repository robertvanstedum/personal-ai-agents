"""A copy of a slow source, kept fresh in the background so no turn waits for it (#841, section C).

``cos-scheduler`` keeps two: the Board's newest notes, and the portal's part of the waiting list. Each has its own
reader, key and state, and the same rules:

1. it is refreshed every ``EVERY_S``, one refresh at a time;
2. only a successful read replaces the copy and its time; a failed read leaves both as they were;
3. a copy older than ``MAX_AGE_S`` is not used;
4. its time is when its own read began, so it never looks newer than what it holds;
5. ``discard`` drops it at once: a refresh already running is not kept, and another runs after it.

The copy lives in one process. cos-scheduler runs one gunicorn worker (docker/Dockerfile.cos-scheduler), and the tool
bindings already refuse more than one.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, NamedTuple

EVERY_S = 60.0
MAX_AGE_S = 300.0
_log = logging.getLogger("cos.background_copy")


class Held(NamedTuple):
    value: Any
    read_at: float          # Unix time, for showing


class BackgroundCopy:
    def __init__(self, name: str, read: Callable[[], Any], *, clock=time.time, monotonic=time.monotonic):
        """``read`` returns the new value, or raises: whatever it raises counts as a failed read."""
        self._name, self._read, self._clock, self._monotonic = name, read, clock, monotonic
        self._state = threading.Lock()          # held for an instant only, so get() and discard() never wait for a read
        self._refreshing = threading.Lock()
        self._again = threading.Event()
        self._held: tuple[Held, float] | None = None
        self._generation = 0
        self._failing = False

    def get(self) -> Held | None:
        """The copy when it may be used, else None. Never reads the source."""
        with self._state:
            held = self._held
        if held is None or self._monotonic() - held[1] > MAX_AGE_S:
            return None
        return held[0]

    def discard(self) -> None:
        """The source has just changed: drop the copy, refuse a read that began before now, and read again."""
        with self._state:
            self._generation += 1
            self._held = None
        self._again.set()

    def refresh(self) -> bool:
        """One read. True when its result was kept. A refresh already running is left to finish alone."""
        if not self._refreshing.acquire(blocking=False):
            return False
        try:
            with self._state:
                generation = self._generation
            read_at, began = self._clock(), self._monotonic()
            try:
                value = self._read()
            except Exception as exc:  # noqa: BLE001 - any failure leaves the copy and its time as they were
                if not self._failing:
                    _log.warning("%s: not read (%s); trying again every %d s", self._name, type(exc).__name__, EVERY_S)
                self._failing = True
                return False
            if self._failing:
                _log.info("%s: read again", self._name)
            self._failing = False
            with self._state:
                if generation != self._generation:
                    return False
                self._held = (Held(value, read_at), began)
            return True
        finally:
            self._refreshing.release()

    def start(self) -> "BackgroundCopy":
        threading.Thread(target=self._run, name=f"cos-copy-{self._name}", daemon=True).start()
        return self

    def _run(self) -> None:
        while True:
            self._again.clear()                 # before the read: a discard during it brings the next one at once
            self.refresh()
            self._again.wait(EVERY_S)
