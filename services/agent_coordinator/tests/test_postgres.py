import functools
import multiprocessing as mp
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

import psycopg2
import pytest

from services.agent_coordinator import Coordinator, Duty, LeaseLost, LeaseStore

DSN = os.environ.get('COORDINATOR_TEST_DSN')
pytestmark = pytest.mark.skipif(not DSN, reason='requires private disposable coordinator PostgreSQL fixture')


def connect(dsn):
    return psycopg2.connect(dsn, connect_timeout=2)


def store(instance='a', **kwargs):
    return LeaseStore(functools.partial(connect, DSN), installation='synthetic', environment='test',
                      instance=instance, session=str(uuid4()), **kwargs)


def sql(query, params=()):
    conn = connect(DSN)
    try:
        with conn, conn.cursor() as cur:
            cur.execute(query, params)
            return cur.fetchall() if cur.description else None
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def isolated():
    from psycopg2.extensions import parse_dsn
    config = parse_dsn(DSN)
    assert config['dbname'] == 'coordinator_synthetic'
    assert config['host'].startswith('/private/tmp/coordinator-pg-')
    assert not config.get('hostaddr')
    sql(Path(__file__).resolve().parents[1].joinpath('sql/001_duty_leases.sql').read_text())
    sql('''CREATE TABLE IF NOT EXISTS public.synthetic_work
        (id integer PRIMARY KEY, completed_by text, generation bigint);
        TRUNCATE agent_coordinator.duty_leases, public.synthetic_work''')


def finish(cur, token, limit):
    cur.execute('''SELECT id FROM public.synthetic_work WHERE completed_by IS NULL
                   ORDER BY id LIMIT %s FOR UPDATE''', (limit,))
    ids = [r[0] for r in cur.fetchall()]
    for job in ids:
        cur.execute('UPDATE public.synthetic_work SET completed_by=%s,generation=%s WHERE id=%s',
                    (token.instance, token.generation, job))
    return len(ids)


def fail_after_write(cur, token, limit):
    finish(cur, token, limit)
    raise RuntimeError('synthetic failure')


def hang(entered, cur, token, limit):
    finish(cur, token, limit)
    entered.set()
    time.sleep(30)
    return 1


def wait_for(predicate, timeout=6):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError('bounded wait expired')


def expire(duty='recover'):
    sql("UPDATE agent_coordinator.duty_leases SET expires_at=clock_timestamp()-interval '1 second' WHERE duty=%s", (duty,))


def test_takeover_rejects_stale_renew_release_and_write():
    a, b = store(), store('b')
    old = a.acquire('recover')
    assert old.generation == 1
    assert b.acquire('recover') is None
    assert a.acquire('recover') is None
    expire()
    new = b.acquire('recover')
    assert new.generation == 2
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    for operation in (a.renew, a.release, lambda t: a.recover_once(t, finish, max_items=1)):
        with pytest.raises(LeaseLost):
            operation(old)
    assert b.recover_once(new, finish, max_items=1) == 1
    assert sql('SELECT completed_by FROM synthetic_work') == [('b',)]


def test_restart_same_instance_gets_new_session():
    a, restarted = store(), store()
    old = a.acquire('recover')
    assert restarted.acquire('recover') is None
    a.release(old)
    new = restarted.acquire('recover')
    assert new.session != old.session and new.generation == 2
    with pytest.raises(LeaseLost):
        restarted.renew(old)


def test_scope_isolation():
    a = store()
    token = a.acquire('recover')
    b = LeaseStore(a.connect, installation='different', environment='test', instance='a', session=a.session)
    assert b.acquire('recover').generation == 1
    with pytest.raises(LeaseLost):
        b.recover_once(token, finish, max_items=1)
    assert a.acquire('other').generation == 1


def test_exception_and_invalid_count_roll_back():
    a = store()
    token = a.acquire('recover')
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    with pytest.raises(RuntimeError):
        a.recover_once(token, fail_after_write, max_items=1)
    def invalid(cur, token, limit):
        finish(cur, token, limit)
        return limit + 1
    with pytest.raises(ValueError):
        a.recover_once(token, invalid, max_items=1)
    assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]


def test_expiry_during_callback_rolls_back():
    a = store(lease_ms=150, sql_timeout_ms=150)
    token = a.acquire('recover')
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    def slow(cur, token, limit):
        finish(cur, token, limit)
        cur.execute('SELECT pg_sleep(.09)')
        cur.execute('SELECT pg_sleep(.09)')
        return 1
    with pytest.raises(LeaseLost):
        a.recover_once(token, slow, max_items=1)
    assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]


def test_renew_checks_database_clock_after_lock_wait():
    a = store(lease_ms=300, sql_timeout_ms=300)
    token = a.acquire('recover')
    blocker = connect(DSN)
    errors = []
    try:
        with blocker.cursor() as cur:
            cur.execute('SELECT * FROM agent_coordinator.duty_leases FOR UPDATE')
        def renew():
            try:
                a.renew(token)
            except Exception as exc:
                errors.append(exc)
        # Let most of the lease elapse, then wait behind a lock past expiry.
        time.sleep(.20)
        t = threading.Thread(target=renew)
        t.start()
        time.sleep(.15)
        blocker.commit()
        t.join(2)
        assert not t.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], LeaseLost)
    finally:
        blocker.close()


def acquire_process(dsn, instance, gate, output):
    s = LeaseStore(functools.partial(connect, dsn), installation='synthetic', environment='test',
                   instance=instance, session=str(uuid4()))
    gate.wait(5)
    token = s.acquire('recover')
    output.put((instance, token.generation if token else None))


def test_two_processes_compete_on_first_insert():
    ctx = mp.get_context('spawn')
    gate, output = ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=acquire_process, args=(DSN, name, gate, output)) for name in ('a', 'b')]
    try:
        for p in procs:
            p.start()
        gate.set()
        answers = [output.get(timeout=8) for _ in procs]
        assert sorted(v for _, v in answers if v is not None) == [1]
        for p in procs:
            p.join(3)
            assert p.exitcode == 0
    finally:
        for p in procs:
            if p.is_alive():
                p.kill()
            p.join()
        output.close()


def coordinator_process(dsn, name, stop):
    c = Coordinator(functools.partial(connect, dsn), installation='synthetic', environment='test',
                    instance=name, duties=[Duty('recover', finish, max_items=1, timeout_s=.6)],
                    lease_ms=1200, sql_timeout_ms=500, poll_s=.05)
    c.run(stop)


def test_two_duty_processes_owner_kill_and_restart_recovery():
    ctx = mp.get_context('spawn')
    stops = [ctx.Event(), ctx.Event()]
    procs = [ctx.Process(target=coordinator_process, args=(DSN, name, stop))
             for name, stop in zip(('a', 'b'), stops)]
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    try:
        for p in procs:
            p.start()
        wait_for(lambda: sql('SELECT completed_by FROM synthetic_work')[0][0] is not None)
        owner, generation = sql('SELECT completed_by,generation FROM synthetic_work')[0]
        index = ('a', 'b').index(owner)
        # Owner is idle between batches; no child work survives to act externally.
        procs[index].kill()
        procs[index].join(3)
        sql('INSERT INTO synthetic_work VALUES (2,NULL,NULL)')
        wait_for(lambda: sql('SELECT completed_by FROM synthetic_work WHERE id=2')[0][0] is not None)
        replacement, new_generation = sql('SELECT completed_by,generation FROM synthetic_work WHERE id=2')[0]
        assert replacement != owner and new_generation > generation
        stops[1-index].set()
        procs[1-index].join(4)
        assert procs[1-index].exitcode == 0
        # SIGTERM/stop releases without waiting for lease expiry.
        assert store('restart').acquire('recover') is not None
    finally:
        for process, stop in zip(procs, stops):
            # A SIGKILL can strand a multiprocessing.Event's internal semaphore.
            # Do not touch the dead process's event; it needs no shutdown signal.
            if process.is_alive():
                stop.set()
        for p in procs:
            p.join(3)
            if p.is_alive():
                p.kill()
                p.join()


def test_hung_callback_terminated_and_transaction_rolled_back():
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    entered = mp.get_context('spawn').Event()
    c = Coordinator(functools.partial(connect, DSN), installation='synthetic', environment='test',
                    instance='a', duties=[Duty('recover', functools.partial(hang, entered), max_items=1, timeout_s=1.2)],
                    lease_ms=3000, sql_timeout_ms=2500)
    start = time.monotonic()
    assert c.tick(threading.Event()) == {'recover': 'timeout'}
    assert entered.is_set(), 'must kill an active callback, not just spawning a process'
    assert time.monotonic() - start < 3
    c.shutdown()
    b = store('b')
    token = b.acquire('recover')
    assert token is not None
    assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]
    assert b.recover_once(token, finish, max_items=1) == 1


def test_stop_interrupts_batch_and_releases():
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    entered = mp.get_context('spawn').Event()
    c = Coordinator(functools.partial(connect, DSN), installation='synthetic', environment='test',
                    instance='a', duties=[Duty('recover', functools.partial(hang, entered), timeout_s=3)],
                    lease_ms=5000, sql_timeout_ms=4000)
    stop = threading.Event()
    def stop_after_entry():
        entered.wait(5)
        stop.set()
    timer = threading.Thread(target=stop_after_entry)
    timer.start()
    try:
        c.run(stop, install_signal_handlers=False)
    finally:
        stop.set()
        timer.join(6)
    assert entered.is_set()
    assert store('b').acquire('recover') is not None
    assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]


def test_bounded_batch_leaves_pending_work_for_next_pass():
    sql('INSERT INTO synthetic_work SELECT n,NULL,NULL FROM generate_series(1,3) AS n')
    a = store()
    token = a.acquire('recover')
    assert a.recover_once(token, finish, max_items=2) == 2
    a.renew(token)
    assert a.recover_once(token, finish, max_items=2) == 1
    assert a.recover_once(token, finish, max_items=2) == 0


def unavailable():
    raise psycopg2.OperationalError('synthetic unavailable')


def test_database_failure_never_invokes_handler():
    c = Coordinator(unavailable, installation='synthetic', environment='test', instance='a',
                    duties=[Duty('recover', finish)])
    assert c.tick(threading.Event()) == {'recover': 'unavailable'}
    assert c.tokens == {}


def test_invalid_configuration():
    with pytest.raises(ValueError):
        store(lease_ms=-1)
    with pytest.raises(ValueError):
        Duty('recover', finish, max_items=0)
    with pytest.raises(ValueError):
        Coordinator(unavailable, installation='synthetic', environment='test', instance='a',
                    duties=[Duty('recover', finish), Duty('recover', finish)])


def crash_parent_process(dsn, entered, child_pid):
    c = Coordinator(functools.partial(connect, dsn), installation='synthetic', environment='test',
                    instance='crash', duties=[Duty('recover', functools.partial(orphan_batch, entered, child_pid),
                                                  timeout_s=1.5)], lease_ms=3000, sql_timeout_ms=2500)
    c.run(threading.Event())


def orphan_batch(entered, child_pid, cur, token, limit):
    child_pid.value = os.getpid()
    return hang(entered, cur, token, limit)


def test_parent_killed_during_batch_child_deadline_rolls_back():
    ctx = mp.get_context('spawn')
    entered, pid = ctx.Event(), ctx.Value('i', 0)
    p = ctx.Process(target=crash_parent_process, args=(DSN, entered, pid))
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    try:
        p.start()
        assert entered.wait(5)
        assert pid.value > 0
        p.kill()
        p.join(3)
        def child_gone():
            try:
                os.kill(pid.value, 0)
            except ProcessLookupError:
                return True
            return False
        wait_for(child_gone, timeout=4)
        assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]
        wait_for(lambda: sql('SELECT expires_at < clock_timestamp() FROM agent_coordinator.duty_leases')[0][0])
        b = store('b')
        assert b.recover_once(b.acquire('recover'), finish, max_items=1) == 1
    finally:
        if p.is_alive():
            p.kill()
        p.join(3)
        if pid.value:
            try:
                os.kill(pid.value, 9)
            except ProcessLookupError:
                pass


def secret_failure(cur, token, limit):
    raise RuntimeError('SYNTHETIC_SECRET_MUST_NOT_APPEAR')


def test_child_failure_does_not_log_payload(capfd):
    c = Coordinator(functools.partial(connect, DSN), installation='synthetic', environment='test',
                    instance='a', duties=[Duty('recover', secret_failure)])
    try:
        assert c.tick(threading.Event()) == {'recover': 'failed'}
        captured = capfd.readouterr()
        assert 'SYNTHETIC_SECRET_MUST_NOT_APPEAR' not in captured.err + captured.out
        assert 'Traceback' not in captured.err
    finally:
        c.shutdown()


def test_takeover_waits_for_inflight_transaction_then_old_batch_rolls_back():
    sql('INSERT INTO synthetic_work VALUES (1,NULL,NULL)')
    a, b = store(lease_ms=300, sql_timeout_ms=300), store('b')
    token = a.acquire('recover')
    entered = threading.Event()
    failures = []
    def slow(cur, token, limit):
        finish(cur, token, limit)
        entered.set()
        cur.execute('SELECT pg_sleep(.20)')
        cur.execute('SELECT pg_sleep(.20)')
        return 1
    def old_batch():
        try:
            a.recover_once(token, slow, max_items=1)
        except Exception as exc:
            failures.append(exc)
    thread = threading.Thread(target=old_batch)
    thread.start()
    try:
        assert entered.wait(2)
        successor = b.acquire('recover')  # Waits on the old callback's row lock.
        thread.join(2)
        assert len(failures) == 1 and isinstance(failures[0], LeaseLost)
        assert successor.generation == token.generation + 1
        assert sql('SELECT completed_by FROM synthetic_work') == [(None,)]
        assert b.recover_once(successor, finish, max_items=1) == 1
    finally:
        thread.join(2)
