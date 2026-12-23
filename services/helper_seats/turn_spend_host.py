"""Host dispatch for TurnSpend. Off unless MINIMOI_TURN_SPEND=1.

When the flag is on, the host must supply an explicit ledger root, daily cap,
per-attempt bound, and task cap. Missing or invalid values refuse before any
provider call. Helper seats keep using Ledger directly; they are not callers.
"""
from __future__ import annotations

import os

from .spend import AlreadyCalled, AllocationConflict, CapReached, Ledger
from .turn_spend import CALLERS, ConflictingAttempt, TurnSpend

FLAG = "MINIMOI_TURN_SPEND"
ROOT_ENV = "MINIMOI_TURN_SPEND_ROOT"
DAILY_ENV = "MINIMOI_TURN_SPEND_DAILY_CAP"
BOUND_ENV = "MINIMOI_TURN_SPEND_BOUND_USD"
TASK_CAP_ENV = "MINIMOI_TURN_SPEND_TASK_CAP"
TASK_SPENT_ENV = "MINIMOI_TURN_SPEND_TASK_SPENT"
TASK_ID_ENV = "MINIMOI_TURN_SPEND_TASK_ID"


class SpendRefused(RuntimeError):
    """Flag on with incomplete bounds, or the ledger refused the attempt."""


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1"


def _number(env, name):
    raw = env.get(name)
    if raw is None or raw == "":
        raise SpendRefused("turn spend is on but " + name + " was not supplied")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise SpendRefused("turn spend " + name + " is not a number") from exc
    if value < 0:
        raise SpendRefused("turn spend " + name + " is not a number")
    return value


def adapter(environ=None) -> TurnSpend | None:
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "1":
        return None
    root = env.get(ROOT_ENV)
    if not root:
        raise SpendRefused("turn spend is on but " + ROOT_ENV + " was not supplied")
    try:
        return TurnSpend(Ledger(root, daily_cap=_number(env, DAILY_ENV)))
    except (OSError, ValueError) as exc:
        raise SpendRefused("turn spend ledger is unavailable") from exc


def _stream_response(result) -> bool:
    """True when the object is a reply whose body the caller has not read yet. Do not call .json() on it.

    A reply opened for streaming is told by its own state, not by its content type: Master Craftsman's relay
    streams ``application/x-ndjson``, and reading that here held every line back until the reply ended, so the
    run id bound too late and each tool call was refused (staging, 22 to 23 December 2026)."""
    if getattr(result, "_content_consumed", None) is False and getattr(result, "raw", None) is not None:
        return True                              # requests: opened with stream=True and not read
    headers = getattr(result, "headers", None)
    if headers is not None:
        try:
            ctype = str(headers.get("Content-Type") or headers.get("content-type") or "")
        except (TypeError, AttributeError):
            ctype = ""
        if "event-stream" in ctype.lower() or "ndjson" in ctype.lower():
            return True
    request = getattr(result, "request", None)
    if request is not None and getattr(request, "stream", False):
        return True
    return False


def usage_from_response(result):
    """USD from a trusted provider receipt only.

    Tokens, missing cost, bools, conflicting fields, and unread streams stay
    unknown. Never consume an SSE body here — the caller still needs first
    progress, Stop, and run-id bind before any tool fires.
    """
    if result is None or _stream_response(result):
        return None
    payload = result
    if not isinstance(result, dict):
        json_fn = getattr(result, "json", None)
        if callable(json_fn):
            try:
                payload = json_fn()
            except (TypeError, ValueError, AttributeError):
                return None
    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage") if "usage" in payload else None
    top = payload.get("cost_usd") if "cost_usd" in payload else None
    nested = usage.get("cost_usd") if isinstance(usage, dict) and "cost_usd" in usage else None
    if isinstance(top, bool) or isinstance(nested, bool):
        return None
    if top is not None and nested is not None:
        try:
            if float(top) != float(nested):
                return None
        except (TypeError, ValueError):
            return None
    raw = top if top is not None else nested
    if raw is None:
        return None
    try:
        amount = float(raw)
    except (TypeError, ValueError):
        return None
    if amount < 0 or amount != amount or amount == float("inf"):
        return None
    return amount


def run_host_attempt(*, caller, work_ref, attempt_ref, route_ref, invoke,
                     usage_of=None, task_id=None, environ=None):
    """Reserve then invoke when the flag is on. Otherwise invoke once, unchanged."""
    env = os.environ if environ is None else environ
    spend = adapter(env)
    if spend is None:
        return None, invoke()
    if caller not in CALLERS:
        raise SpendRefused("invalid caller")
    bound = _number(env, BOUND_ENV)
    task_cap = _number(env, TASK_CAP_ENV)
    spent_raw = env.get(TASK_SPENT_ENV, "0")
    try:
        task_spent = float(spent_raw)
    except (TypeError, ValueError) as exc:
        raise SpendRefused("turn spend " + TASK_SPENT_ENV + " is not a number") from exc
    work = env.get(TASK_ID_ENV) or task_id or work_ref
    try:
        return spend.run_attempt(
            caller=caller, work_ref=work_ref, attempt_ref=attempt_ref, route_ref=route_ref,
            bound_usd=bound, task_id=work, task_cap=task_cap, task_spent=task_spent,
            invoke=invoke, usage_of=usage_from_response if usage_of is None else usage_of)
    except (CapReached, AlreadyCalled, ConflictingAttempt, AllocationConflict, ValueError) as exc:
        raise SpendRefused(str(exc) or type(exc).__name__) from exc
