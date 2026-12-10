"""Real PostgreSQL control ordering; no process-containment claim."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import threading
import time
import unittest
from uuid import uuid4

from postgres_fixture_support import DSN, PostgresFixture
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import Command, ExecutionScope, ScopedControls, Target


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class Controls(PostgresFixture, unittest.TestCase):
    migrations = ('core/minimoi_actions/sql/004_action_receipts.sql',
                  'core/minimoi_actions/sql/005_action_grants.sql',
                  'core/minimoi_actions/sql/007_installation_authority.sql',
                  'core/minimoi_actions/sql/010_scoped_controls.sql')

    def setUp(self):
        self.pin = EpochPin('control-' + uuid4().hex, 'dev', str(uuid4()))
        self.store = ScopedControls()
        self.scope = ExecutionScope('owner', 'child', 'claude', ('parent',))
        with self.connect() as conn:
            InstallationAuthority().initialize(conn, self.pin)
            InstallationAuthority().activate(conn, self.pin)

    def command(self, kind='task', id='child', **kwargs):
        return Command(str(uuid4()), Target(kind, id), kwargs.get('action', 'stop'),
                       kwargs.get('version', 0), 'owner-session-proof', 'canonical-revision-1')

    def apply(self, command, principal='owner'):
        with self.connect() as conn:
            return self.store.command(conn, self.pin, principal, command)

    def allowed(self, scope=None, pin=None):
        with self.connect() as conn:
            return self.store.check(conn, pin or self.pin, scope or self.scope)

    def test_task_stop_persists_until_exact_resume_and_replay_is_original_receipt(self):
        command = self.command()
        receipt = self.apply(command)
        self.assertEqual(receipt, self.apply(command))
        with self.assertRaisesRegex(ActionContractError, 'stopped'):
            self.allowed()
        self.assertTrue(self.allowed(replace(self.scope, task_id='other')))
        self.assertTrue(self.allowed(replace(self.scope, principal='other')))
        with self.assertRaisesRegex(ActionContractError, 'version_changed'):
            self.apply(self.command(action='resume'))
        self.apply(self.command(action='resume', version=1))
        self.assertTrue(self.allowed())
        self.assertEqual(receipt, self.apply(command))
        with self.assertRaisesRegex(ActionContractError, 'request_reused'):
            self.apply(replace(command, action='resume'))

    def test_subtree_blocks_future_descendants_without_enumeration(self):
        self.apply(self.command('subtree', 'parent'))
        for scope in (self.scope, replace(self.scope, task_id='new-child'),
                      ExecutionScope('owner', 'parent', 'other-seat')):
            with self.assertRaisesRegex(ActionContractError, 'stopped'):
                self.allowed(scope)
        self.assertTrue(self.allowed(replace(self.scope, ancestors=())))

    def test_seat_and_installation_scope(self):
        self.apply(self.command('seat', 'claude'))
        with self.assertRaisesRegex(ActionContractError, 'stopped'):
            self.allowed(replace(self.scope, task_id='another-task'))
        self.assertTrue(self.allowed(replace(self.scope, seat='codex')))
        self.apply(self.command('installation', self.pin.installation))
        with self.assertRaisesRegex(ActionContractError, 'stopped'):
            self.allowed(replace(self.scope, principal='another-owner', seat='codex'))

    def test_control_survives_restore_and_stale_epoch_cannot_resume(self):
        self.apply(self.command())
        successor = replace(self.pin, epoch=str(uuid4()))
        with self.connect() as conn:
            InstallationAuthority().rotate(conn, self.pin, successor)
            InstallationAuthority().activate(conn, successor)
        with self.assertRaisesRegex(ActionContractError, 'stopped'):
            self.allowed(pin=successor)
        with self.assertRaisesRegex(ActionContractError, 'epoch_stale'):
            self.apply(self.command(action='resume', version=1))

    def test_borrowed_transaction_rollback_is_not_acknowledgment(self):
        conn = self.connect()
        try:
            self.store.command(conn, self.pin, 'owner', self.command())
            conn.rollback()
        finally:
            conn.close()
        self.assertTrue(self.allowed())
        conn = self.connect()
        try:
            conn.autocommit = True
            with self.assertRaises(ValueError):
                self.store.command(conn, self.pin, 'owner', self.command())
        finally:
            conn.close()

    def test_old_repeatable_read_snapshot_cannot_bypass_later_stop(self):
        conn = self.connect()
        try:
            conn.set_session(isolation_level='REPEATABLE READ')
            with conn.cursor() as cur:
                cur.execute('SELECT count(*) FROM guild.mc_scoped_controls')
                cur.fetchone()
            self.apply(self.command())
            with self.assertRaisesRegex(ActionContractError, 'isolation_required'):
                self.store.check(conn, self.pin, self.scope)
            with self.assertRaisesRegex(ActionContractError, 'isolation_required'):
                self.store.command(conn, self.pin, 'owner', self.command(action='resume', version=1))
        finally:
            conn.close()

    def test_stop_and_admission_serialize_even_before_control_row_exists(self):
        held = self.connect()
        ready = threading.Event()
        pids = []
        def stop():
            with self.connect() as conn:
                pids.append(conn.get_backend_pid()); ready.set()
                return self.store.command(conn, self.pin, 'owner', self.command())
        try:
            self.store.check(held, self.pin, self.scope)
            with ThreadPoolExecutor(1) as pool:
                pending = pool.submit(stop)
                self.assertTrue(ready.wait(2))
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    with self.connect() as probe, probe.cursor() as cur:
                        cur.execute('SELECT wait_event_type FROM pg_stat_activity WHERE pid=%s', (pids[0],))
                        if cur.fetchone() == ('Lock',):
                            break
                    time.sleep(.01)
                else:
                    self.fail('Stop did not wait for admitted transaction')
                self.assertFalse(pending.done())
                held.commit()
                self.assertEqual(pending.result(3)['desired'], 'stopped')
            with self.assertRaisesRegex(ActionContractError, 'stopped'):
                self.allowed()
        finally:
            held.close()
