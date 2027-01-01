"""Simulated case clock. Time zero is stored_at. No real timers."""

from datetime import datetime, timedelta, timezone
from time import monotonic

from .constants import MAX_SIMULATED_S, MAX_WALL_S
from .errors import BoundError, RejectedInput


def parse_utc(value):
    if not isinstance(value, str) or not value.endswith("Z"):
        raise RejectedInput("bad_timestamp", "timestamps must be UTC Zulu", {"value": value})
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError as exc:
        raise RejectedInput("bad_timestamp", "unreadable UTC timestamp", {"value": value}) from exc
    return parsed.replace(tzinfo=timezone.utc)


def format_utc(instant):
    return instant.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class WallBudget:
    """One invocation may use at most MAX_WALL_S of process time."""

    def __init__(self, limit_s=MAX_WALL_S):
        self.limit_s = limit_s
        self.started = monotonic()

    def elapsed(self):
        return monotonic() - self.started

    def check(self):
        if self.elapsed() > self.limit_s:
            raise BoundError("wall_time", "invocation exceeded wall-time cap", {"limit_s": self.limit_s})


class SimulatedClock:
    def __init__(self, stored_at, now_s=0, cutoff_s=120):
        self.stored_at = stored_at if isinstance(stored_at, datetime) else parse_utc(stored_at)
        self.now_s = int(now_s)
        self.cutoff_s = int(cutoff_s)

    def instant(self):
        return self.stored_at + timedelta(seconds=self.now_s)

    def iso(self):
        return format_utc(self.instant())

    def advance_to(self, target_s):
        target_s = int(target_s)
        if target_s < self.now_s:
            raise RejectedInput("clock_rewound", "simulated clock cannot run backwards")
        if target_s > MAX_SIMULATED_S:
            raise BoundError(
                "simulated_time",
                "simulated time exceeded cap",
                {"target_s": target_s, "limit_s": MAX_SIMULATED_S},
            )
        self.now_s = target_s
        return self.now_s
