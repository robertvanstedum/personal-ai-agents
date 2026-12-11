"""The notices as the running service last saved them, for another process on the same host (the morning record's
reading, scripts/morning/in_flight.py). It reads two files: no sweep, no send, nothing written, no lock file made.
The service writes both atomically."""
from __future__ import annotations

import time
from types import SimpleNamespace

from . import sources as src
from .store import Store

OLD_FLOOR_S = 300          # a sweep this recent is current, however short the sweep interval


class Saved:
    def __init__(self, settings, *, clock=time.time):
        self._files = Store(settings.root)
        self._sweep_seconds, self._clock = settings.sweep_seconds, clock
        self.store = SimpleNamespace(read=self._files.load)

    def coverage_view(self) -> dict:
        """What the last saved sweep could not read; a source it does not name, or a sweep that is old, is unread."""
        state = self._files.read_state()
        at = (state.get("sweep") or {}).get("at")
        coverage = state.get("coverage") or {}
        unread = sorted({n for n, c in coverage.items() if c in ("unavailable", "missing", "truncated")}
                        | {n for n in src.STORES if n not in coverage})
        if not isinstance(at, (int, float)) or self._clock() - at > max(2 * self._sweep_seconds, OLD_FLOOR_S):
            unread.append("a current sweep")
        return {"unavailable": unread}
