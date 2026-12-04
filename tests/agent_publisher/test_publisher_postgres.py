"""Synthetic target + real disposable PostgreSQL; no network or publications."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import threading
import unittest
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'minimoi_actions'))
from postgres_fixture_support import DSN, PostgresFixture
from core.agent_publisher import Publication, QualityEvidence, Identity, Check, Review, Readback, Publisher
from core.minimoi_actions.context import ActionContext, ActionContractError
from core.minimoi_actions.grants import CapabilityRule, GrantDefinition, GrantStore, GrantExecution
from core.minimoi_actions.receipts import EffectIntent, ReceiptStore


class Crash(BaseException):
    pass


class Repository:
    """Trusted test double: production integration must authenticate its inputs."""
    def __init__(self, pub, authority, artifact, evidence):
        self.pub, self.authority, self.data, self.evidence = pub, authority, artifact, evidence
        self.stopped = False
        self.verifier_allowed = True
        self.epoch = pub.restore_epoch

    def load(self, conn, principal, environment, operation_id):
        return self.pub

    def execution(self, conn, pub):
        if self.stopped or self.epoch != pub.restore_epoch:
            raise ActionContractError('task_fenced')
        return self.authority

    def artifact(self, pub):
        return self.data

    def quality(self, conn, pub):
        return self.evidence

    def authorize_readback(self, conn, pub):
        if not self.verifier_allowed:
            raise ActionContractError('verifier_denied')


class NonIdempotentTarget:
    """Every send physically appends, including identical IDs. No dedup help."""
    def __init__(self):
        self.effects, self.evidence = [], {}
        self.send_count = 0
        self.mode = None
        self.read_mode = None
        self.version = 'target-v1'
        self.after = lambda: None
        self.lock = threading.Lock()

    def send(self, pub, artifact, deadline):
        with self.lock:
            self.send_count += 1
            if self.mode == 'before':
                raise TimeoutError('synthetic pre-effect loss')
            if self.mode == 'crash_before':
                raise Crash()
            if datetime.now(timezone.utc) >= deadline:
                raise TimeoutError('target deadline elapsed')
            if self.version != pub.target_version:
                raise ValueError('target version conflict')
            self.effects.append((pub.request.arguments_sha256, artifact))
        self.after()
        if self.mode == 'after':
            raise TimeoutError('synthetic result loss')
        if self.mode == 'crash_after':
            raise Crash()
        return {'untrusted': 'success'}

    def readback(self, pub):
        if self.read_mode == 'unavailable':
            raise OSError('synthetic read failure')
        if self.read_mode == 'wrong':
            return Readback('matched', '0' * 64, str(uuid4()))
        if self.read_mode == 'no_evidence':
            return Readback('matched', pub.request.arguments_sha256)
        matches = [x for x in self.effects if x[0] == pub.request.arguments_sha256]
        if len(matches) != 1 or hashlib.sha256(matches[0][1]).hexdigest() != pub.artifact_sha256:
            return Readback('unknown')
        ref = str(uuid4())
        self.evidence[ref] = matches[0]  # persisted synthetic target observation
        return Readback('matched', pub.request.arguments_sha256, ref)


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class PublisherPostgresTests(PostgresFixture, unittest.TestCase):
    migrations = ('core/minimoi_actions/sql/004_action_receipts.sql',
                  'core/minimoi_actions/sql/005_action_grants.sql')

    @contextmanager
    def db(self):
        conn = self.connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def setUp(self):
        with self.db() as conn, conn.cursor() as cur:
            cur.execute('TRUNCATE guild.mc_action_grants,guild.mc_action_receipts,guild.mc_action_events CASCADE')
        data = b'one immutable synthetic artifact, including publication metadata'
        self.pub = Publication(str(uuid4()), 'synthetic-owner', 'dev', 'synthetic-install', 'epoch-1',
            'task-1', 'control-1', hashlib.sha256(data).hexdigest(), 'base-sha', 'result-sha',
            'fake-target', 'target-v1', str(uuid4()), ('unit',))
        self.grants = GrantStore({'artifact.publish': CapabilityRule(1, True, True)})
        grant_id, proposal = str(uuid4()), str(uuid4())
        expires = datetime.now(timezone.utc) + timedelta(minutes=5)
        context = ActionContext('synthetic-owner', 'publisher', 'dev', 'conversation', 'owner-turn',
            'dispatch', 1, expires, 'policy-1', 'role-1', 'private', 'zero-spend', (grant_id,), 'task-1')
        intent = EffectIntent(self.pub.operation_id, self.pub.request, grant_id=grant_id,
                              proposal_id=proposal, expected_target_version=self.pub.target_version)
        self.grant = GrantDefinition(grant_id, 'synthetic-owner', 'dev', 'conversation', ('owner-turn',),
            ('publisher',), 'policy-1', 'artifact.publish', 1, (self.pub.request.arguments_sha256,), 1,
            expires, work_id='task-1', proposal_id=proposal, approved_operation_id=self.pub.operation_id,
            approval_expires_at=expires, expected_target_version=self.pub.target_version)
        with self.db() as conn:
            self.grants.issue(conn, self.grant)
        author = Identity('author', 'author-session', 'family-a', 'host-a')
        reviewer = Identity('reviewer', 'review-session', 'family-b', 'host-b')
        check = Check('unit', self.pub.artifact_sha256, 'a' * 64, 'b' * 64, ('pytest',), 0, 'passed', reviewer)
        review = Review(self.pub.artifact_sha256, reviewer, 'approved', (), 'c' * 64)
        evidence = QualityEvidence(self.pub.quality_ref, *self.pub.scope[:2], self.pub.task_id,
                                   self.pub.artifact_sha256, author, (check,), (review,))
        self.repo = Repository(self.pub, GrantExecution(self.grants, context, intent, 'policy-1'), data, evidence)
        self.target = NonIdempotentTarget()
        self.service = Publisher(self.connect, self.repo, self.target, worker_id='publisher-fixture')

    def publish(self):
        return self.service.publish(*self.pub.scope)

    def reconcile(self):
        return self.service.reconcile(*self.pub.scope)

    def row(self):
        with self.db() as conn:
            return ReceiptStore().read(conn, *self.pub.scope)

    def expire(self):
        with self.db() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second'")

    def revoke(self):
        with self.db() as conn:
            self.grants.revoke(conn, *self.pub.scope[:2], self.grant.grant_id)

    def assert_no_effect(self):
        self.assertEqual(self.target.send_count, 0)
        with self.db() as conn, conn.cursor() as cur:
            cur.execute('SELECT count(*) FROM guild.mc_action_receipts')
            self.assertEqual(cur.fetchone()[0], 0)

    def test_success_and_duplicate_result_loss_use_one_receipt(self):
        first = self.publish()
        self.assertEqual(first['state'], 'verified')
        self.assertEqual(self.publish(), first)
        self.assertEqual(self.reconcile(), first)
        self.assertEqual(len(self.target.effects), 1)
        self.assertEqual(self.target.send_count, 1)
        self.assertIn(first['evidence_refs'][0], self.target.evidence)

    def test_eight_concurrent_publishers_send_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            rows = list(pool.map(lambda _: self.publish(), range(8)))
        self.assertEqual(len({r['receipt_id'] for r in rows}), 1)
        self.assertEqual(self.row()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)
        with self.db() as conn, conn.cursor() as cur:
            cur.execute('SELECT consumed_operations FROM guild.mc_action_grants')
            self.assertEqual(cur.fetchone()[0], 1)

    def test_target_accepted_then_reply_lost_is_read_back(self):
        self.target.mode = 'after'
        self.assertEqual(self.publish()['state'], 'verified')
        self.assertEqual(len(self.target.effects), 1)

    def test_target_not_reached_remains_unknown_without_resend(self):
        self.target.mode = 'before'
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.target.send_count, 1)
        self.assertEqual(self.target.effects, [])

    def test_process_loss_after_effect_before_checkpoint(self):
        self.target.mode = 'crash_after'
        with self.assertRaises(Crash):
            self.publish()
        self.assertEqual(self.row()['state'], 'dispatched')
        self.assertEqual(self.publish()['state'], 'dispatched')
        self.expire()
        self.assertEqual(self.reconcile()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)

    def test_process_loss_after_dispatch_before_effect_holds(self):
        self.target.mode = 'crash_before'
        with self.assertRaises(Crash):
            self.publish()
        self.expire()
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.target.effects, [])
        self.assertEqual(self.target.send_count, 1)

    def test_readback_failure_then_revocation_preserves_truth(self):
        self.target.read_mode = 'unavailable'
        self.assertEqual(self.publish()['state'], 'unknown')
        self.revoke()
        self.repo.stopped = True
        self.repo.data = b'no artifact access needed to observe historical truth'
        self.repo.evidence = None
        with self.assertRaises(ActionContractError):
            self.publish()
        self.target.read_mode = None
        self.assertEqual(self.reconcile()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)

    def test_revocation_in_flight_does_not_erase_effect(self):
        self.target.after = self.revoke
        self.assertEqual(self.publish()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)

    def test_lease_expires_in_flight_old_result_cannot_authorize_retry(self):
        self.target.after = self.expire
        self.assertEqual(self.publish()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)

    def test_lying_or_missing_readback_proof_never_verifies(self):
        for mode in ('wrong', 'no_evidence', 'unavailable'):
            with self.subTest(mode=mode):
                self.target.read_mode = mode
                if not self.target.effects:
                    self.assertEqual(self.publish()['state'], 'unknown')
                self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.target.send_count, 1)

    def test_two_target_matches_hold_without_resend(self):
        self.target.read_mode = 'unavailable'
        self.publish()
        self.target.effects.append(self.target.effects[0])
        self.target.read_mode = None
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.target.send_count, 1)

    def test_target_version_changed_before_dispatch_never_publishes(self):
        self.target.version = 'target-v2'
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.target.effects, [])
        self.target.version = 'target-v1'
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.target.send_count, 1)

    def test_missing_failed_skipped_and_waived_checks_block_even_drafts(self):
        original = self.repo.evidence
        cases = [None, replace(original, checks=())]
        for status, code in (('failed', 1), ('skipped', None), ('waived', 0), ('passed', True), ('passed', 1)):
            cases.append(replace(original, checks=(replace(original.checks[0], status=status, exit_code=code),)))
        for evidence in cases:
            self.repo.evidence = evidence
            with self.subTest(evidence=evidence), self.assertRaises(ActionContractError):
                self.publish()
            self.assert_no_effect()

    def test_self_review_changed_artifact_and_blocking_dissent_denied(self):
        original = self.repo.evidence
        review = original.reviews[0]
        for bad in (replace(review, reviewer=original.author),
                    replace(review, reviewer=replace(review.reviewer, session=original.author.session)),
                    replace(review, artifact_sha256='f' * 64),
                    replace(review, blocking_findings=('unresolved-P1',)),
                    replace(review, verdict='rejected'), replace(review, report_sha256='')):
            self.repo.evidence = replace(original, reviews=(review, bad))
            with self.subTest(bad=bad), self.assertRaises(ActionContractError):
                self.publish()
            self.assert_no_effect()

    def test_test_provenance_environment_and_complete_profile_required(self):
        original = self.repo.evidence
        for checks in ((replace(original.checks[0], runner=original.author),),
                       (replace(original.checks[0], environment_sha256=''),),
                       (replace(original.checks[0], log_sha256=''),),
                       (replace(original.checks[0], command=()),),
                       (replace(original.checks[0], name='worker-chosen'),),
                       original.checks * 2):
            self.repo.evidence = replace(original, checks=checks)
            with self.assertRaises(ActionContractError):
                self.publish()
            self.assert_no_effect()

    def test_artifact_bytes_cannot_change_after_review(self):
        self.repo.data += b'changed'
        with self.assertRaisesRegex(ActionContractError, 'artifact_mismatch'):
            self.publish()
        self.assert_no_effect()

    def test_exact_target_artifact_and_evidence_binding_cannot_be_swapped(self):
        for field, value in (('target', 'other-target'), ('target_version', 'other-version'),
                             ('artifact_sha256', 'f'*64), ('quality_ref', str(uuid4())),
                             ('draft', False), ('result_revision', 'different-result')):
            self.repo.pub = replace(self.pub, **{field: value})
            with self.subTest(field=field), self.assertRaisesRegex(ActionContractError, 'authority_binding'):
                self.publish()
            self.assert_no_effect()

    def test_reconciliation_also_checks_original_receipt_binding(self):
        self.target.read_mode = 'unavailable'
        self.publish()
        self.repo.pub = replace(self.pub, target='wrong-target')
        with self.assertRaisesRegex(ActionContractError, 'receipt_binding'):
            self.reconcile()
        self.assertEqual(self.row()['state'], 'unknown')

    def test_reconciliation_rejects_foreign_capability_and_version(self):
        self.target.read_mode = 'unavailable'
        self.publish()
        for capability, version in (('different.operation', 1), ('artifact.publish', 2)):
            with self.db() as conn, conn.cursor() as cur:
                cur.execute('UPDATE guild.mc_action_receipts SET capability=%s,capability_version=%s',
                            (capability, version))
            with self.assertRaisesRegex(ActionContractError, 'receipt_binding'):
                self.reconcile()
        self.assertEqual(self.row()['state'], 'unknown')

    def test_revoked_grant_stop_epoch_and_policy_refuse_new_dispatch(self):
        self.repo.stopped = True
        with self.assertRaisesRegex(ActionContractError, 'task_fenced'):
            self.publish()
        self.repo.stopped = False
        self.repo.epoch = 'new-epoch'
        with self.assertRaisesRegex(ActionContractError, 'task_fenced'):
            self.publish()
        self.repo.epoch = self.pub.restore_epoch
        original = self.repo.authority
        self.repo.authority = replace(original, current_policy_version='new-policy')
        with self.assertRaisesRegex(ActionContractError, 'policy_changed'):
            self.publish()
        self.repo.authority = original
        self.revoke()
        with self.assertRaisesRegex(ActionContractError, 'grant_revoked'):
            self.publish()
        self.assert_no_effect()

    def test_foreign_scope_and_unauthenticated_reconciler_denied(self):
        for scope in (('someone-else', 'dev', self.pub.operation_id),
                      (self.pub.principal_id, 'prod', self.pub.operation_id)):
            with self.assertRaisesRegex(ActionContractError, 'scope_mismatch'):
                self.service.publish(*scope)
        self.target.read_mode = 'unavailable'
        self.publish()
        self.repo.verifier_allowed = False
        with self.assertRaisesRegex(ActionContractError, 'verifier_denied'):
            self.reconcile()
        self.assertEqual(self.target.send_count, 1)

    def test_no_reconciliation_claim_can_dispatch(self):
        self.target.read_mode = 'unavailable'
        self.publish()
        with self.db() as conn:
            lease = ReceiptStore().claim(conn, *self.pub.scope, 'verifier', mode='reconcile')
        with self.db() as conn, self.assertRaisesRegex(ActionContractError, 'dispatch_refused'):
            ReceiptStore().dispatch(conn, lease, authority=self.repo.authority)
        self.assertEqual(self.target.send_count, 1)

    def test_dispatch_commit_ack_loss_never_calls_target_or_retries(self):
        connect = self.connect
        class LostCommit:
            def __init__(self):
                self.conn = connect()
            def __getattr__(self, name):
                return getattr(self.conn, name)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                self.conn.__exit__(*args)
                if args[0] is None:
                    raise Crash('lost commit acknowledgment')
        self.service.connect = LostCommit
        with self.assertRaises(Crash):
            self.publish()
        self.service.connect = connect
        self.assertEqual(self.row()['state'], 'dispatched')
        self.assertEqual(self.publish()['state'], 'dispatched')
        self.expire()
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertEqual(self.target.send_count, 0)

    def test_dispatch_transaction_rollback_allows_safe_first_send(self):
        original = self.service.receipts.dispatch
        def fail(conn, *args, **kwargs):
            original(conn, *args, **kwargs)
            raise Crash('before commit')
        self.service.receipts.dispatch = fail
        with self.assertRaises(Crash):
            self.publish()
        self.assert_no_effect()
        self.service.receipts.dispatch = original
        self.assertEqual(self.publish()['state'], 'verified')
        self.assertEqual(self.target.send_count, 1)
