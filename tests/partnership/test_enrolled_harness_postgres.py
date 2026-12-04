"""Installed harness composition, actual Journal/PG; no monkeypatched admit."""
import pytest
from tests.mc_delegation_dispatcher import test_scoped_execution_postgres as scoped
from services.partnership_tasks.harness_port import HarnessDispatcher
from services.partnership_tasks.outbox import HarnessRefused


@pytest.fixture(scope='module')
def schema():
    if not scoped.DSN:
        pytest.skip('requires disposable MC_BINDING_TEST_DSN')
    scoped.ScopedDispatcherTests.setUpClass()
    try:
        yield
    finally:
        scoped.ScopedDispatcherTests.tearDownClass()


@pytest.fixture
def case(schema):
    c = scoped.ScopedDispatcherTests('test_actual_approval_and_enrollment')
    try:
        c.setUp()
        c.port = HarnessDispatcher(c.store, c.port.read_outbox, owner='principal',
                                   root_admission=c.port.root_admission)
        yield c
    finally:
        try:
            c.tearDown()
        finally:
            c.doCleanups()


def test_real_harness_borrows_actual_root_guard(case):
    case.admit()
    case.check()
    assert len(case.rows()) == 1


def test_enrolled_harness_cannot_omit_root_lineage(case):
    case.port.root_admission = None
    with pytest.raises(HarnessRefused, match='dispatcher_lineage_required'):
        case.port.admit('unused', 'sha256:'+'0'*64,
                        task_id=case.tid, fence_generation=1, attempt=1)
    assert not case.rows()


def test_real_harness_stopped_task_does_not_admit(case):
    case.scope.activate(case.connect)
    case.stop()
    case.request()
    assert case.send() == 'refused'
    assert not case.rows()


def test_stale_installation_refusal_is_recorded_by_drainer(case):
    from uuid import uuid4
    from core.minimoi_actions.installation import EpochPin, InstallationAuthority
    case.scope.activate(case.connect)
    case.request()
    with case.connect() as conn:
        InstallationAuthority().rotate(conn, case.pin,
            EpochPin(case.pin.installation, 'dev', str(uuid4())))
    assert case.send() == 'refused'
    assert not case.rows()


def test_different_journal_cannot_borrow_admission_guard(case):
    from services.partnership_tasks.root_admission import JournalRootAdmission
    from tests.partnership import synth
    other = synth.service(case.tmp/'other-journal', environment='dev')
    case.port.root_admission = JournalRootAdmission(other, 'tok-drainer')
    with pytest.raises(HarnessRefused, match='dispatcher_lineage_required'):
        case.port.admit('unused', 'sha256:'+'0'*64,
                        task_id=case.tid, fence_generation=1, attempt=1)
    assert not case.rows()


def test_expiry_at_commit_is_recorded_as_refusal(case, monkeypatch):
    from contextlib import contextmanager
    original = case.scope.transaction_checks
    @contextmanager
    def expires_after_work(conn):
        with original(conn):
            yield
            # Expire the actual fixture enrollment after admission work, before
            # the scope's mandatory final check. The transaction must roll back.
            with conn.cursor() as cur:
                cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE installation=%s",
                            (case.pin.installation,))
    monkeypatch.setattr(case.scope, 'transaction_checks', expires_after_work)
    case.scope.activate(case.connect)
    case.request()
    assert case.send() == 'refused'
    assert not case.rows()
