"""Shared pre-dispatch budget and attempt accounting for MC, CoS, and voice.

Trusted host bounds only. Reserve before any host invoke. Never assume zero,
replay, infer spend, or contact a provider. Unknown, unpriced, failed, stopped,
and pending late usage stay reserved until verified settlement.

Integration (Codex / MC, CoS, voice):
    from services.helper_seats.spend import Ledger
    from services.helper_seats.turn_spend import TurnSpend

    spend = TurnSpend(Ledger(root, daily_cap=explicit_daily))
    reservation, result = spend.run_attempt(
        caller='MC', work_ref=opaque, attempt_ref=opaque, route_ref=opaque,
        bound_usd=explicit, task_id=work, task_cap=explicit, task_spent=explicit,
        invoke=host_bound_callable, usage_of=host_usage_extractor)  # usage_of optional
    spend.late_usage(caller=..., work_ref=..., attempt_ref=..., route_ref=...,
                     actual_usd=verified)  # identical amount charges once
    spend.run_plan_then_api(..., allow_api_fallback=configured_bool, plan_ok=...)
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from .spend import AlreadyCalled, AllocationConflict, CapReached, Ledger

__all__ = (
    'CALLERS', 'PRICED', 'UNPRICED', 'UNKNOWN', 'FAILED', 'STOPPED', 'LATE',
    'ConflictingAttempt', 'UnknownAttempt', 'Reservation', 'TurnSpend', 'call_key',
    'AlreadyCalled', 'AllocationConflict', 'CapReached', 'Ledger',
)


CALLERS = frozenset({'MC', 'CoS', 'voice'})
PRICED = 'priced'
UNPRICED = 'unpriced'
UNKNOWN = 'unknown'
FAILED = 'failed'
STOPPED = 'stopped'
LATE = 'late'


class ConflictingAttempt(ValueError):
    """This call identity is already recorded with different bounds or provenance."""


class UnknownAttempt(LookupError):
    """No durable reservation for this identity; cannot charge or replay."""


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError('invalid allowance')
    return float(value)


def _text(value, what):
    if not isinstance(value, str) or not value:
        raise ValueError('invalid ' + what)
    return value


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def call_key(caller: str, work_ref: str, attempt_ref: str, route_ref: str) -> str:
    """Durable opaque identity. Work, attempt, and route define the call; raw refs never appear."""
    if caller not in CALLERS:
        raise ValueError('invalid caller')
    material = '\n'.join(('v1', _text(work_ref, 'work'), _text(attempt_ref, 'attempt'),
                          _text(route_ref, 'route')))
    return _digest(material)


def _purpose(caller: str, work_ref: str, attempt_ref: str, route_ref: str) -> str:
    return '.'.join((caller, _digest(work_ref)[:16], _digest(attempt_ref)[:16], _digest(route_ref)[:16]))


class Reservation:
    __slots__ = ('key', 'path', 'bound_usd', 'task_id', 'caller', 'purpose')

    def __init__(self, key, path, bound_usd, task_id, caller, purpose):
        self.key = key
        self.path = Path(path)
        self.bound_usd = bound_usd
        self.task_id = task_id
        self.caller = caller
        self.purpose = purpose


class TurnSpend:
    """One adapter. MC, CoS, and voice share the supplied ledger and explicit caps."""

    def __init__(self, ledger: Ledger):
        if not isinstance(ledger, Ledger):
            raise TypeError('ledger required')
        self.ledger = ledger

    def spent_today(self) -> float:
        return self.ledger.spent_today()

    def _find_path(self, key: str) -> Path | None:
        found = list(self.ledger.root.glob('????-??-??/' + key + '.json'))
        if len(found) > 1:
            raise ConflictingAttempt(key)
        return found[0] if found else None

    def _existing_row(self, path: Path) -> dict:
        return json.loads(path.read_text())  # damaged records stay unavailable, never zero

    def reservation_for(self, *, caller, work_ref, attempt_ref, route_ref) -> Reservation:
        key = call_key(caller, work_ref, attempt_ref, route_ref)
        path = self._find_path(key)
        if path is None:
            raise UnknownAttempt(key)
        row = self._existing_row(path)
        return Reservation(key, path, _amount(row['bound_usd']), row['task_id'], caller, row.get('purpose', ''))

    def reserve_attempt(self, *, caller, work_ref, attempt_ref, route_ref, bound_usd,
                        task_id, task_cap, task_spent, part=None) -> Reservation:
        """Hold budget before invocation. Each retry and each route is its own attempt."""
        key = call_key(caller, work_ref, attempt_ref, route_ref)
        bound = _amount(bound_usd)
        purpose = _purpose(caller, work_ref, attempt_ref, route_ref)
        task_id = _text(task_id, 'task identity')
        try:
            path = self.ledger.reserve(
                key, bound_usd=bound, task_spent=_amount(task_spent), task_cap=_amount(task_cap),
                purpose=purpose, task_id=task_id, part=part)
        except AlreadyCalled:
            path = self._find_path(key)
            if path is None:
                raise
            row = self._existing_row(path)
            same = (row.get('task_id') == task_id and abs(_amount(row['bound_usd']) - bound) <= 1e-12
                    and row.get('part') == part)
            if not same:
                raise ConflictingAttempt(key)
            raise AlreadyCalled(key)
        return Reservation(key, path, bound, task_id, caller, purpose)

    def complete(self, reservation: Reservation, actual_usd) -> None:
        """Verified usage only. Same amount is idempotent; a different amount fails closed."""
        Ledger.settle(reservation.path, _amount(actual_usd))

    def late_usage(self, *, caller, work_ref, attempt_ref, route_ref, actual_usd) -> Reservation:
        reservation = self.reservation_for(
            caller=caller, work_ref=work_ref, attempt_ref=attempt_ref, route_ref=route_ref)
        self.complete(reservation, actual_usd)
        return reservation

    def run_attempt(self, *, caller, work_ref, attempt_ref, route_ref, bound_usd,
                    task_id, task_cap, task_spent, invoke, usage_of=None, part=None):
        """Reserve, then run the host callable once. Missing usage stays reserved."""
        if not callable(invoke):
            raise TypeError('invoke must be a host callable')
        if usage_of is not None and not callable(usage_of):
            raise TypeError('usage_of must be a host callable')
        reservation = self.reserve_attempt(
            caller=caller, work_ref=work_ref, attempt_ref=attempt_ref, route_ref=route_ref,
            bound_usd=bound_usd, task_id=task_id, task_cap=task_cap, task_spent=task_spent, part=part)
        result = invoke()
        if usage_of is not None:
            amount = usage_of(result)
            if amount is not None:
                self.complete(reservation, amount)
        return reservation, result

    def run_plan_then_api(self, *, caller, work_ref, task_id, task_cap, task_spent,
                          plan_attempt, plan_route, plan_bound, plan_invoke,
                          api_attempt, api_route, api_bound, api_invoke,
                          allow_api_fallback, plan_ok, usage_of=None, part=None):
        """Plan-first. API fallback only when configured, and only after its own reservation."""
        if allow_api_fallback is not True and allow_api_fallback is not False:
            raise ValueError('allow_api_fallback must be an explicit bool')
        if not callable(plan_ok):
            raise TypeError('plan_ok must be a host callable')
        route, reservation, result = 'plan', *self.run_attempt(
            caller=caller, work_ref=work_ref, attempt_ref=plan_attempt, route_ref=plan_route,
            bound_usd=plan_bound, task_id=task_id, task_cap=task_cap, task_spent=task_spent,
            invoke=plan_invoke, usage_of=usage_of, part=part)
        if plan_ok(result) or not allow_api_fallback:
            return route, reservation, result
        return 'api', *self.run_attempt(
            caller=caller, work_ref=work_ref, attempt_ref=api_attempt, route_ref=api_route,
            bound_usd=api_bound, task_id=task_id, task_cap=task_cap, task_spent=task_spent,
            invoke=api_invoke, usage_of=usage_of, part=part)
