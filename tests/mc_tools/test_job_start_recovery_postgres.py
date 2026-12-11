"""A04: real PostgreSQL process-death and concurrency regressions; synthetic jobs only."""
import os
import json
from pathlib import Path
import threading
import time
from datetime import timedelta
import unittest
from unittest.mock import patch

from test_tool_path_postgres import Base, CONV, DSN, OWNER
from core.mc_tools import effects, job_starts, offers
from core.mc_tools.proposals import ToolProposals, _db_now


class Crash(BaseException):
    pass


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class JobStartRecovery(Base, unittest.TestCase):
    def offer(self):
        self.call('minimoi_delegate_research', {'agent': 'claude-code', 'title': 'Synthetic research'})
        return str(self.one('SELECT proposal_id FROM guild.mc_tool_proposals')[0])

    def props(self, **kw):
        self.starts = getattr(self, 'starts', [])
        kw.setdefault('start_research', lambda p: self.starts.append(p) or ('started', job_starts.job_id(p)))
        kw.setdefault('lookup_job', lambda p: ('absent', None))
        return ToolProposals(self.connect, principal=OWNER, environment='dev', policy=self.policy,
                             read_shown=self.read_shown, **kw)

    def prepare(self, props):
        pid = self.offer()
        with patch.object(props, 'recover_job_start_once', side_effect=Crash):
            with self.assertRaises(Crash):
                self.say(props, 'yes', 'confirm')
        self.assertEqual(self.receipts()[-1][:2], ('delegate.start_research', 'prepared'))
        return pid

    def expire_lease(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE state='dispatched'")

    def test_process_death_before_approval_commit_rolls_back_everything(self):
        self.offer()
        props = self.props()
        child = os.fork()
        if child == 0:
            with patch.object(effects, 'prepare_exact', side_effect=lambda *a: os._exit(72)):
                self.say(props, 'yes', 'confirm')
            os._exit(99)
        self.assertEqual(os.waitpid(child, 0)[1], 72 << 8)
        self.assertEqual(self.one('SELECT state FROM guild.mc_tool_proposals')[0], 'pending')
        self.assertEqual(len(self.receipts()), 1)
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_action_grants WHERE definition->>'capability'='delegate.start_research'")[0], 0)
        self.assertEqual(props._confirm(CONV, 'confirm')['operation']['state'], 'verified')

    def test_process_death_after_approval_commit_recovers_prepared_intent(self):
        pid = self.offer()
        props = self.props()
        child = os.fork()
        if child == 0:
            props.recover_job_start_once = lambda *a: os._exit(73)
            self.say(props, 'yes', 'confirm')
            os._exit(99)
        self.assertEqual(os.waitpid(child, 0)[1], 73 << 8)
        self.assertEqual(self.receipts()[-1][:2], ('delegate.start_research', 'prepared'))
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(len(self.starts), 1)
        self.assertTrue(props._confirm(CONV, 'confirm')['operation']['repeated'])

    def test_the_same_yes_to_a_start_made_before_this_module_reports_it(self):
        self.offer()
        earlier = self.props(lookup_job=None, start_research=lambda p: ('started', 'j-earlier'))   # main's own path
        self.assertEqual(self.say(earlier, 'yes', 'confirm')['operation']['state'], 'verified')
        again = self.props()._confirm(CONV, 'confirm')['operation']
        self.assertEqual((again['state'], again['repeated'], again.get('code')), ('verified', True, None))
        self.assertEqual(self.starts, [])

    def test_the_portals_yes_says_queued_not_running_when_no_runner_can_take_it(self):
        """11 Dec 2026: the portal always gives lookup_job, so its yes is answered here, not by proposals._run_research."""
        self.offer()
        said = self.say(self.props(runner_away=lambda actor: {'since': None}), 'yes', 'confirm')
        self.assertTrue(said['reply'].startswith("Queued, not running. Your Mac can't be reached ("), said)
        self.assertIn('within 30 minutes', said['reply'])
        self.assertEqual((said['operation']['state'], len(self.starts)), ('verified', 1))

    def test_concurrent_recovery_enqueues_once(self):
        props = self.props()
        pid = self.prepare(props)
        barrier = threading.Barrier(3)
        results, errors = [], []
        def run():
            try:
                barrier.wait()
                results.append(props.recover_job_start_once(pid))
            except BaseException as exc:
                errors.append(exc)
        threads = [threading.Thread(target=run) for _ in range(2)]
        for t in threads:
            t.start()
        barrier.wait()
        for t in threads:
            t.join(8)
        self.assertFalse(errors)
        self.assertFalse(any(t.is_alive() for t in threads))
        self.assertEqual(len(results), 2)
        self.assertEqual(len(self.starts), 1)
        self.assertEqual(self.receipts()[-1][1], 'verified')

    def test_process_death_after_dispatch_before_enqueue_never_retries_absence(self):
        props = self.props()
        pid = self.prepare(props)
        child = os.fork()
        if child == 0:
            with patch.object(effects.GRANTS, 'recheck_execution', side_effect=os_exit_on_second_check()):
                props.recover_job_start_once(pid)
            os._exit(99)
        self.assertEqual(os.waitpid(child, 0)[1], 75 << 8)
        self.assertEqual(self.receipts()[-1][1], 'dispatched')
        self.expire_lease()
        result = props.recover_job_start_once(pid)
        self.assertEqual(result['operation']['state'], 'unknown')
        self.assertEqual(self.starts, [])
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'unknown')

    def test_process_death_after_durable_enqueue_before_receipt_finish_recovers(self):
        target = Path(self.tmp.name) / 'synthetic-enqueue.json'
        def enqueue(p):
            p['_start_admit']()
            with target.open('w') as f:
                json.dump({'id': job_starts.job_id(p), 'identity': job_starts.identity(p)}, f)
                f.flush()
                os.fsync(f.fileno())
            os._exit(76)
        def lookup(p):
            kept = json.loads(target.read_text())
            assert kept['identity'] == job_starts.identity(p)
            return 'started', kept['id']
        props = self.props(start_research=enqueue, lookup_job=lookup)
        pid = self.prepare(props)
        child = os.fork()
        if child == 0:
            props.recover_job_start_once(pid)
            os._exit(99)
        self.assertEqual(os.waitpid(child, 0)[1], 76 << 8)
        self.assertTrue(target.exists())
        self.assertEqual(self.receipts()[-1][1], 'dispatched')
        self.expire_lease()
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_evidence WHERE kind='delegate_research'")[0], 1)

    def test_lost_ack_is_reconciled_after_revocation_without_redispatch(self):
        durable = {}
        def enqueue(p):
            durable['id'] = job_starts.job_id(p)
            raise OSError('lost ack after local durable enqueue')
        props = self.props(start_research=enqueue, lookup_job=lambda p: ('started', durable['id']))
        pid = self.offer()
        self.assertEqual(self.say(props, 'yes', 'confirm')['operation']['state'], 'unknown')
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_action_grants SET revoked_at=clock_timestamp()")
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_evidence WHERE kind='delegate_research'")[0], 1)

    def test_pending_recovery_rechecks_revocation_expiry_and_policy(self):
        for change, expected in [('revoked', 'grant_revoked'), ('expired', 'grant_expired'), ('policy', 'policy_changed')]:
            with self.subTest(change=change):
                if change != 'revoked':
                    self.tearDown()
                    self.setUp()
                    self.starts = []
                props = self.props()
                with patch.object(props, '_clock', (lambda cur: _db_now(cur) - offers.EXECUTION_GRACE + timedelta(seconds=.2)) if change == 'expired' else _db_now):
                    pid = self.prepare(props)
                if change == 'policy':
                    self.install_policy('replacement')
                else:
                    with self.connect() as conn, conn.cursor() as cur:
                        if change == 'revoked':
                            cur.execute("UPDATE guild.mc_action_grants SET revoked_at=clock_timestamp()")
                        else:
                            time.sleep(.25)
                result = props.recover_job_start_once(pid)
                self.assertEqual(result['operation']['state'], 'refused')
                self.assertEqual(result['operation']['code'], expected)
                self.assertEqual(self.starts, [])
                self.assertEqual(self.receipts()[-1][1], 'cancelled')
                self.assertEqual(self.one("SELECT outcome->>'reason' FROM guild.mc_tool_evidence WHERE kind='delegate_research'")[0], expected)

    def test_changed_payload_and_cross_scope_do_not_start(self):
        props = self.props()
        pid = self.prepare(props)
        wrong = ToolProposals(self.connect, principal='another-owner', environment='dev', lookup_job=lambda p: ('absent', None))
        self.assertEqual(wrong.recover_job_start_once(pid)['operation']['state'], 'refused')
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_tool_proposals SET payload=jsonb_set(payload,'{title}','\"Changed\"')")
        self.assertEqual(props.recover_job_start_once(pid)['operation']['code'], 'intent_conflict')
        self.assertEqual(self.starts, [])

    def test_unavailable_policy_holds_prepared_then_recovers_once(self):
        props = self.props()
        pid = self.prepare(props)
        with patch.object(props, '_policy_now', return_value=None):
            self.assertEqual(props.recover_job_start_once(pid)['operation']['code'], 'policy_unavailable')
        self.assertEqual(self.receipts()[-1][1], 'prepared')
        self.assertEqual(self.starts, [])
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'verified')
        self.assertEqual(len(self.starts), 1)

    def test_changed_owner_note_is_an_intent_conflict(self):
        props = self.props()
        pid = self.prepare(props)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_tool_proposals SET owner_turn_id='different-owner-note'")
        self.assertEqual(props.recover_job_start_once(pid)['operation']['code'], 'intent_conflict')
        self.assertEqual(self.starts, [])

    def test_cancel_committed_in_dispatch_enqueue_gap_prevents_enqueue(self):
        props = self.props()
        pid = self.prepare(props)
        original = effects.GRANTS.recheck_execution
        checks = []
        def cancel_before_enqueue(conn, context, intent, **kw):
            checks.append(1)
            if len(checks) == 5:
                with self.connect() as other:
                    effects.RECEIPTS.cancel(other, OWNER, 'dev', intent.operation_id)
            return original(conn, context, intent, **kw)
        with patch.object(effects.GRANTS, 'recheck_execution', side_effect=cancel_before_enqueue):
            result = props.recover_job_start_once(pid)
        self.assertEqual(result['operation']['code'], 'job_start_cancelled')
        self.assertEqual(self.starts, [])

    def test_expiry_during_adapter_preparation_is_checked_at_creation(self):
        def slow(p):
            time.sleep(.3)
            p['_start_admit']()
            self.starts.append(p)
            return 'started', job_starts.job_id(p)
        props = self.props(start_research=slow)
        with patch.object(props, '_clock', lambda cur: _db_now(cur) - offers.EXECUTION_GRACE + timedelta(seconds=.2)):
            pid = self.prepare(props)
        self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'unknown')
        self.assertEqual(self.starts, [])

    def test_lookup_failure_or_wrong_job_identity_stays_unknown(self):
        def boom(p):
            raise OSError('uncertain enqueue')
        props = self.props(start_research=boom)
        pid = self.offer()
        self.assertEqual(self.say(props, 'yes', 'confirm')['operation']['state'], 'unknown')
        for lookup in (lambda p: ('started', 'j-wrong'), boom, lambda p: ('conflict', None)):
            props.lookup_job = lookup
            self.assertEqual(props.recover_job_start_once(pid)['operation']['state'], 'unknown')


def os_exit_on_second_check():
    # dispatch calls recheck four times (claim before/after lock and dispatch before/after lock).
    original = effects.GRANTS.recheck_execution
    calls = []
    def check(*a, **kw):
        calls.append(1)
        if len(calls) == 5:
            os._exit(75)
        return original(*a, **kw)
    return check
