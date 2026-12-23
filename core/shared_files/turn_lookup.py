"""Synthetic in-process lead tools. Only the trusted dispatcher binds a turn."""
from dataclasses import dataclass
from math import isfinite

from core.shared_files.broker import Context
from core.shared_files.planning_sources import Snapshot, select
from core.shared_files.resolver import Resolver

_VIEWS = ('working', 'branch', 'published')


@dataclass(frozen=True, eq=False)
class PrivateTurn:
    """Create once per authenticated turn. Retire on Stop or completion."""
    context: Context


@dataclass(frozen=True)
class PlanningHit:
    source: str
    version: str
    revision: str
    checked: float
    topic: str


def _blank(value):
    return type(value) is not str or not value.strip()


def _host_clock(clock, max_age):
    if not callable(clock) or type(max_age) not in (int, float) or type(max_age) is bool:
        raise PermissionError
    if not isfinite(max_age) or max_age <= 0:
        raise PermissionError
    now = clock()
    if type(now) not in (int, float) or type(now) is bool or not isfinite(now) or now < 0:
        raise PermissionError
    return now, max_age


def _fresh(snapshot, clock, max_age):
    now, limit = _host_clock(clock, max_age)
    checked = snapshot.checked
    age = now - checked
    if age < 0 or not age < limit:
        raise LookupError


def _hits(snapshot, rows):
    return tuple(
        PlanningHit(snapshot.source, snapshot.version, row.revision, snapshot.checked, row.topic)
        for row in rows
    )


def bind_lookup(adapter, turn, current, *, snapshots=None, clock=None, max_age=None):
    """current() reads this chat's active turn from the host, never tool input."""
    if type(turn) is not PrivateTurn or type(turn.context) is not Context:
        raise PermissionError
    context = turn.context
    if any(type(value) is not str or not value.strip()
           for value in (context.owner, context.actor, context.chat)):
        raise PermissionError

    def authority():
        return context if current() is turn else None

    resolver = Resolver(adapter, context, authority)

    def take(view, planning):
        resolver._guard()
        if snapshots is None or clock is None or max_age is None or not callable(snapshots):
            raise PermissionError
        if view not in _VIEWS or _blank(planning):
            raise ValueError
        _host_clock(clock, max_age)
        snapshot = snapshots(view)
        if snapshot is not None and (type(snapshot) is not Snapshot or snapshot.source != view):
            raise ValueError
        rows = select(snapshot, planning)
        _fresh(snapshot, clock, max_age)
        return snapshot, rows

    def planning_lookup(planning, view):
        first = take(view, planning)
        second = take(view, planning)
        if first != second:
            raise LookupError
        resolver._guard()
        snapshot, rows = second
        return _hits(snapshot, rows)

    def lookup(*, query=None, reference=None, planning=None, view=None):
        if planning is None and view is None:
            if (query is None) == (reference is None):
                raise ValueError("Supply one search string or revision reference")
            if reference is None:
                return resolver.find(query)
            return resolver.read(reference)
        if query is not None or reference is not None or planning is None or view is None:
            raise ValueError
        return planning_lookup(planning, view)

    return lookup
