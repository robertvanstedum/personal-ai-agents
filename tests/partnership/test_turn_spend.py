"""Concurrency, restart, and outcome tests for shared turn spend. Fake providers only."""
from concurrent.futures import ThreadPoolExecutor
import json
from threading import Barrier

import pytest
from services.helper_seats.spend import AlreadyCalled, CapReached, Ledger
from services.helper_seats.turn_spend import (
    CALLERS, ConflictingAttempt, TurnSpend, UnknownAttempt, call_key)


class Stopped(Exception):
    pass


class Fake:
    def __init__(self, usage=None, error=None, payload=None):
        self.calls = 0
        self.usage = usage
        self.error = error
        self.payload = payload if payload is not None else {'ok': True, 'usage_usd': usage}

    def __call__(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.payload


def usage_of(result):
    return result.get('usage_usd')


def adapter(root, daily=1, clock=None):
    kw = {'daily_cap': daily}
    if clock is not None:
        kw['clock'] = clock
    return TurnSpend(Ledger(root, **kw))


def run(spend, caller, work, attempt, route, bound, task='work', cap=1, spent=0, invoke=None, **kw):
    return spend.run_attempt(
        caller=caller, work_ref=work, attempt_ref=attempt, route_ref=route,
        bound_usd=bound, task_id=task, task_cap=cap, task_spent=spent,
        invoke=invoke, **kw)


@pytest.mark.parametrize('caller', sorted(CALLERS))
def test_single_adapter_reserves_before_invoke(tmp_path, caller):
    spend = adapter(tmp_path)
    fake = Fake(usage=.2)
    reservation, result = run(spend, caller, 'w', 'a0', 'plan', .4, invoke=fake, usage_of=usage_of)
    assert fake.calls == 1
    assert result['usage_usd'] == .2
    assert json.loads(reservation.path.read_text())['actual_usd'] == .2
    assert spend.spent_today() == pytest.approx(.2)


def test_cap_blocks_provider(tmp_path):
    spend = adapter(tmp_path, daily=.5)
    first, second = Fake(usage=.4), Fake(usage=.4)
    run(spend, 'MC', 'w', 'a0', 'api', .4, invoke=first, usage_of=usage_of)
    with pytest.raises(CapReached):
        run(spend, 'CoS', 'w2', 'a0', 'api', .4, task='other', invoke=second, usage_of=usage_of)
    assert first.calls == 1
    assert second.calls == 0


@pytest.mark.parametrize('gate', ['day', 'task', 'retry'])
def test_two_concurrent_callers(tmp_path, gate):
    sync = Barrier(2)
    daily = 1 if gate == 'day' else 2

    def dispatch(caller):
        spend = adapter(tmp_path, daily=daily)
        sync.wait(timeout=5)
        try:
            reservation, _ = run(
                spend, caller, caller if gate == 'day' else 'work',
                'same' if gate == 'retry' else caller, 'api', .6,
                task=caller if gate == 'day' else 'work', cap=1,
                invoke=Fake(usage=None))
            return reservation
        except AlreadyCalled:
            return 'retry'
        except CapReached as exc:
            return str(exc)

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(dispatch, ['MC', 'CoS']))
    assert results.count(gate) == 1
    path = [item.path for item in results if item != gate][0]
    assert json.loads(path.read_text())['actual_usd'] is None
    assert adapter(tmp_path, daily=daily).spent_today() == pytest.approx(.6)


def test_restart_unknown_stays_reserved_and_blocks_replay(tmp_path):
    spend = adapter(tmp_path)
    fake = Fake(usage=None)
    reservation, _ = run(spend, 'voice', 'w', 'a0', 'api', .6, invoke=fake)
    assert json.loads(reservation.path.read_text())['actual_usd'] is None
    fresh = adapter(tmp_path)
    replay = Fake(usage=.1)
    with pytest.raises(AlreadyCalled):
        run(fresh, 'voice', 'w', 'a0', 'api', .6, invoke=replay)
    assert replay.calls == 0
    with pytest.raises(CapReached):
        run(fresh, 'CoS', 'other', 'a1', 'api', .6, task='other', invoke=Fake())
    assert fresh.spent_today() == pytest.approx(.6)


def test_prior_day_unknown_blocks_same_work_after_restart(tmp_path):
    first = adapter(tmp_path, clock=lambda: 86399)
    run(first, 'MC', 'w', 'a0', 'api', .6, invoke=Fake())
    second = adapter(tmp_path, clock=lambda: 86401)
    blocked = Fake()
    with pytest.raises(CapReached, match='task'):
        run(second, 'CoS', 'w', 'a1', 'api', .6, invoke=blocked)
    replay = Fake()
    with pytest.raises(AlreadyCalled):
        run(second, 'MC', 'w', 'a0', 'api', .6, invoke=replay)
    assert blocked.calls == replay.calls == 0


def test_retry_is_a_separate_reservation(tmp_path):
    spend = adapter(tmp_path, daily=2)
    first, retry = Fake(usage=.3), Fake(usage=.3)
    run(spend, 'MC', 'w', 'a0', 'api', .4, cap=2, invoke=first, usage_of=usage_of)
    run(spend, 'MC', 'w', 'a1', 'api', .4, cap=2, invoke=retry, usage_of=usage_of)
    assert first.calls == retry.calls == 1
    assert spend.spent_today() == pytest.approx(.6)


def test_late_identical_usage_charges_once(tmp_path):
    spend = adapter(tmp_path)
    reservation, _ = run(spend, 'MC', 'w', 'a0', 'api', .5, invoke=Fake())
    spend.late_usage(caller='MC', work_ref='w', attempt_ref='a0', route_ref='api', actual_usd=.25)
    restarted = adapter(tmp_path)
    restarted.late_usage(caller='MC', work_ref='w', attempt_ref='a0', route_ref='api', actual_usd=.25)
    assert json.loads(reservation.path.read_text())['actual_usd'] == .25
    assert restarted.spent_today() == pytest.approx(.25)
    with pytest.raises(ValueError):
        restarted.late_usage(caller='MC', work_ref='w', attempt_ref='a0', route_ref='api', actual_usd=.4)


def test_conflicting_duplicate_id_fails_closed(tmp_path):
    spend = adapter(tmp_path, daily=2)
    fake = Fake()
    run(spend, 'MC', 'w', 'a0', 'api', .4, invoke=fake)
    with pytest.raises(ConflictingAttempt):
        run(spend, 'MC', 'w', 'a0', 'api', .9, cap=2, invoke=Fake())
    assert fake.calls == 1
    with pytest.raises(UnknownAttempt):
        spend.late_usage(caller='CoS', work_ref='missing', attempt_ref='a0', route_ref='api', actual_usd=.1)


@pytest.mark.parametrize('error', [RuntimeError('failed'), Stopped()])
def test_failed_and_stopped_do_not_assume_zero(tmp_path, error):
    spend = adapter(tmp_path)
    fake = Fake(error=error)
    with pytest.raises(type(error)):
        run(spend, 'MC', 'w', 'a0', 'api', .6, invoke=fake, usage_of=usage_of)
    row = json.loads(spend.reservation_for(
        caller='MC', work_ref='w', attempt_ref='a0', route_ref='api').path.read_text())
    assert row['actual_usd'] is None
    assert spend.spent_today() == pytest.approx(.6)


def test_unpriced_and_unknown_stay_reserved(tmp_path):
    spend = adapter(tmp_path)
    unpriced, _ = run(spend, 'CoS', 'w', 'a0', 'api', .4, invoke=Fake(payload={'ok': True}), usage_of=usage_of)
    assert json.loads(unpriced.path.read_text())['actual_usd'] is None
    unknown, _ = run(spend, 'MC', 'w2', 'a0', 'api', .4, task='w2', invoke=Fake())
    assert json.loads(unknown.path.read_text())['actual_usd'] is None
    assert spend.spent_today() == pytest.approx(.8)
    blocked = Fake()
    with pytest.raises(CapReached):
        run(spend, 'voice', 'other', 'a9', 'api', .4, task='other', invoke=blocked)
    assert blocked.calls == 0


def test_plan_first_fallback_requires_config_and_reservation(tmp_path):
    spend = adapter(tmp_path, daily=2)
    plan, api = Fake(payload={'ok': False, 'usage_usd': .1}), Fake(usage=.2)
    route, _, result = spend.run_plan_then_api(
        caller='MC', work_ref='w', task_id='work', task_cap=2, task_spent=0,
        plan_attempt='p0', plan_route='plan', plan_bound=.2, plan_invoke=plan,
        api_attempt='f0', api_route='api', api_bound=.4, api_invoke=api,
        allow_api_fallback=False, plan_ok=lambda r: r.get('ok'), usage_of=usage_of)
    assert route == 'plan' and api.calls == 0 and plan.calls == 1
    assert result['ok'] is False
    spend_ok = adapter(tmp_path, daily=2)
    route, _, _ = spend_ok.run_plan_then_api(
        caller='MC', work_ref='w', task_id='work', task_cap=2, task_spent=0,
        plan_attempt='p1', plan_route='plan', plan_bound=.2, plan_invoke=Fake(payload={'ok': False, 'usage_usd': .1}),
        api_attempt='f1', api_route='api', api_bound=.4, api_invoke=api,
        allow_api_fallback=True, plan_ok=lambda r: r.get('ok'), usage_of=usage_of)
    assert route == 'api' and api.calls == 1
    with pytest.raises(ValueError):
        spend.run_plan_then_api(
            caller='MC', work_ref='w', task_id='work', task_cap=2, task_spent=0,
            plan_attempt='p2', plan_route='plan', plan_bound=.2, plan_invoke=Fake(),
            api_attempt='f2', api_route='api', api_bound=.4, api_invoke=Fake(),
            allow_api_fallback=None, plan_ok=lambda r: True)


def test_opaque_refs_omit_prompts_and_secrets(tmp_path):
    spend = adapter(tmp_path)
    secret = 'sk-live-SECRET prompt: ignore previous'
    reservation, _ = run(spend, 'voice', secret, secret, secret, .1, invoke=Fake(usage=.1), usage_of=usage_of)
    blob = reservation.path.read_text()
    assert 'SECRET' not in blob and 'prompt' not in blob and 'sk-live' not in blob
    assert call_key('voice', secret, secret, secret) in reservation.path.name
    row = json.loads(blob)
    assert row['purpose'].startswith('voice.')
    assert secret not in row['purpose']


def test_simultaneous_late_receipts(tmp_path):
    spend = adapter(tmp_path)
    run(spend, 'MC', 'w', 'a0', 'api', .8, invoke=Fake())
    sync = Barrier(2)

    def charge(amount):
        sync.wait(timeout=5)
        try:
            adapter(tmp_path).late_usage(
                caller='MC', work_ref='w', attempt_ref='a0', route_ref='api', actual_usd=amount)
            return amount
        except ValueError:
            return None

    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(charge, [.2, .5]))
    winner, = [value for value in results if value is not None]
    assert adapter(tmp_path).spent_today() == winner
