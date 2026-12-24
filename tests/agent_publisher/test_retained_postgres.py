"""Real journal/files/Git/PG; synthetic enrollment and install gate, no live route."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from uuid import uuid4

import test_publisher_postgres as baseline
from test_publisher_postgres import Crash
from postgres_fixture_support import DSN, PostgresFixture
from core.agent_publisher import Publisher, Identity
from core.agent_publisher.retained import Retained, EvidenceBroker, JournalRepository, encoded
from core.agent_publisher.local_checks import LocalChecks
from core.agent_publisher.local_git import LocalGitTarget
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.receipts import EffectIntent, ReceiptStore
from services.partnership_tasks.journal import Journal, Plan, Write


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class RetainedPipelineTests(PostgresFixture, unittest.TestCase):
    migrations = baseline.PublisherPostgresTests.migrations
    db = baseline.PublisherPostgresTests.db
    row = baseline.PublisherPostgresTests.row
    publish = baseline.PublisherPostgresTests.publish
    reconcile = baseline.PublisherPostgresTests.reconcile
    expire = baseline.PublisherPostgresTests.expire
    revoke = baseline.PublisherPostgresTests.revoke

    def setUp(self):
        baseline.PublisherPostgresTests.setUp(self)
        self.tmp = tempfile.TemporaryDirectory(prefix='publisher-adapters-')
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.kept = Retained(root / 'kept')
        bare = root / 'target.git'
        subprocess.run(['/usr/bin/git', 'init', '--bare', '-q', str(bare)], check=True,
                       env={'PATH': '/usr/bin:/bin', 'HOME': str(root), 'GIT_CONFIG_NOSYSTEM': '1',
                            'GIT_CONFIG_GLOBAL': '/dev/null'}, capture_output=True)
        self.target = LocalGitTarget({'offline-ref': (bare, 'refs/heads/publisher/fixture')}, self.kept)
        tree = self.target._git(bare, 'mktree', data=b'').strip().decode()
        base = self.target._git(bare, 'commit-tree', tree, data=b'synthetic base').strip().decode()
        artifact = encoded({'files': {'result.txt': 'verified synthetic content'}, 'message': 'synthetic result'})
        artifact_sha = self.kept.put(artifact)
        result = self.target.prepare_commit('offline-ref', artifact, base)
        self.pub = replace(self.pub, artifact_sha256=artifact_sha, base_revision=base,
                           result_revision=result, target='offline-ref', target_version='absent', control_version='1:1')
        self.task = {'environment': 'dev', 'data_scope': 'synthetic', 'revision': 1, 'fence_generation': 1,
                     'state': 'working', 'artifact_sets': [{'authored_by': ['author'], 'artifacts': [{'digest': 'sha256:' + artifact_sha}]}],
                     'reviews': []}
        self.journal = Journal(root / 'tasks', result_schema='synthetic', clock=lambda: '2026-12-04T04:00:00Z',
                               doc_dirs=('tasks',))
        self.write_task(self.task)
        self.epoch, self.qualified = self.pub.restore_epoch, True
        self.identities = {'author-token': ('author', Identity('author', 'author-session', 'family-a', 'host-a')),
                           'test-token': ('test', Identity('tester', 'test-session', 'family-b', 'host-b')),
                           'review-token': ('review', Identity('reviewer', 'review-session', 'family-c', 'host-c'))}
        def resolve(token, role, pub):
            expected = self.identities.get(token)
            if expected is None or expected[0] != role or pub.scope[:2] != ('synthetic-owner', 'dev'):
                raise ActionContractError('synthetic_session_denied')
            return expected[1]
        self.checks = LocalChecks({'unit': (sys.executable, '-I', '-c',
            'import sys,json; d=json.load(sys.stdin); assert d["files"]["result.txt"] == "verified synthetic content"; print("checked")')})
        self.broker = EvidenceBroker(self.kept, resolve, self.checks)
        self.capture_evidence()
        original = self.repo.authority
        self.context = original.context
        self.intent = replace(original.intent, request=self.pub.request, expected_target_version='absent')
        self.grant = replace(self.grant, argument_digests=(self.pub.request.arguments_sha256,),
                             expected_target_version='absent')
        with self.db() as conn, conn.cursor() as cur:
            cur.execute('TRUNCATE guild.mc_action_grants CASCADE')
            self.grants.issue(conn, self.grant)
        self.repo = JournalRepository(self.kept, self.journal, self.grants, data_scope='synthetic',
                                      authenticate=self.authenticate)
        self.repo.retain_operation(self.pub, self.context, self.intent)
        self.service = Publisher(self.connect, self.repo, self.target, worker_id='offline-publisher')

    def authenticate(self, conn, pub, mode):
        # Explicit synthetic stand-in for enrollment/epoch owner; no production claim.
        if not self.qualified or (mode == 'execute' and self.epoch != pub.restore_epoch):
            raise ActionContractError('synthetic_installation_denied')
        return 'policy-1'

    def capture_evidence(self):
        self.broker.submit('author-token', self.pub, self.kept.get(self.pub.artifact_sha256))
        self.broker.deliver('test-token', 'test', self.pub)
        self.broker.tests('test-token', self.pub)
        self.broker.deliver('review-token', 'review', self.pub)
        self.broker.review('review-token', self.pub, verdict='approved', blocking_findings=(), report=b'Exact artifact inspected.')
        self.broker.seal(self.pub, author_token='author-token', review_tokens=('review-token',))

    def write_task(self, record):
        cid = str(uuid4())
        result = self.journal.run(cid, hashlib.sha256(encoded(record)).hexdigest(),
            lambda: Plan([Write('tasks/task-1.json', record)], record['revision'], 'synthetic-task-write'))
        self.assertEqual(result['outcome'], 'accepted')

    def head(self):
        path, ref = self.target.targets['offline-ref']
        return self.target._git(path, 'rev-parse', '--verify', ref, check=False)

    def test_concrete_pipeline_publishes_exact_commit_and_replays(self):
        row = self.publish()
        self.assertEqual(row['state'], 'verified')
        self.assertEqual(self.head().strip().decode(), self.pub.result_revision)
        self.assertEqual(self.publish(), row)
        self.assertEqual(self.reconcile(), row)
        observation = json.loads(self.kept.resolve(self.pub.scope[:2], 'readback', row['evidence_refs'][0]))
        self.assertEqual(observation['request'], self.pub.request.arguments_sha256)

    def test_concurrent_concrete_pipeline_one_marker_and_receipt(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(lambda _: self.publish(), range(4)))
        self.assertEqual(len({r['receipt_id'] for r in rows}), 1)
        path, _ = self.target.targets['offline-ref']
        refs = self.target._git(path, 'for-each-ref', '--format=%(refname)', 'refs/minimoi-effects').splitlines()
        self.assertEqual(len(refs), 1)
        self.assertEqual(self.row()['state'], 'verified')

    def test_git_result_ack_loss_is_read_back_without_second_send(self):
        original = self.target.send
        calls = []
        def lost(*args):
            calls.append(1)
            original(*args)
            raise OSError('lost target response')
        self.target.send = lost
        self.assertEqual(self.publish()['state'], 'verified')
        self.publish()
        self.assertEqual(len(calls), 1)

    def test_git_dispatch_crash_reconciles_after_revocation(self):
        original = self.target.send
        def crash(*args):
            original(*args)
            raise Crash()
        self.target.send = crash
        with self.assertRaises(Crash):
            self.publish()
        self.expire()
        self.revoke()
        self.write_task({**self.task, 'state': 'canceled', 'revision': 2, 'fence_generation': 2})
        self.assertEqual(self.reconcile()['state'], 'verified')
        with self.assertRaises(ActionContractError):
            self.publish()

    def test_changed_target_before_send_holds_no_marker(self):
        path, ref = self.target.targets['offline-ref']
        self.target._git(path, 'update-ref', ref, self.pub.base_revision)
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.head().strip().decode(), self.pub.base_revision)
        self.target._git(path, 'update-ref', '-d', ref)
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.reconcile()['state'], 'unknown')
        self.assertIsNone(self.head())

    def test_changed_target_after_effect_is_unknown_on_initial_readback(self):
        original = self.target.send
        def changed(*args):
            original(*args)
            path, ref = self.target.targets['offline-ref']
            self.target._git(path, 'update-ref', ref, self.pub.base_revision)
        self.target.send = changed
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.publish()['state'], 'unknown')

    def test_stop_revision_epoch_and_artifact_changes_deny_before_effect(self):
        for task in ({**self.task, 'state': 'failed'}, {**self.task, 'revision': 2},
                     {**self.task, 'fence_generation': 2}, {**self.task, 'artifact_sets': []}):
            self.write_task(task)
            with self.assertRaises(ActionContractError):
                self.publish()
            self.assertIsNone(self.head())
        self.write_task(self.task)
        self.epoch = 'changed'
        with self.assertRaisesRegex(ActionContractError, 'installation_denied'):
            self.publish()

    def test_noncurrent_unresolved_dissent_still_blocks(self):
        self.write_task({**self.task, 'reviews': [{'reviewer': 'peer', 'verdict': 'reject',
                                                'applicable_to_current': False}]})
        with self.assertRaisesRegex(ActionContractError, 'task_review_blocked'):
            self.publish()
        self.assertIsNone(self.head())

    def test_later_old_set_approval_cannot_hide_current_rejection(self):
        self.write_task({**self.task, 'reviews': [
            {'reviewer': 'peer', 'verdict': 'reject', 'applicable_to_current': True},
            {'reviewer': 'peer', 'verdict': 'approve', 'applicable_to_current': False}]})
        with self.assertRaisesRegex(ActionContractError, 'task_review_blocked'):
            self.publish()

    def test_git_late_admitted_completion_is_truth_not_permission_to_retry(self):
        original_send, original_git = self.target.send, self.target._git
        count = []
        def delayed_git(path, *args, **kw):
            if args[0] == 'update-ref':
                time.sleep(.6)
                count.append(1)
            return original_git(path, *args, **kw)
        self.target._git = delayed_git
        self.target.send = lambda pub, raw, deadline: original_send(
            pub, raw, datetime.now(timezone.utc) + timedelta(seconds=.5))
        self.assertEqual(self.publish()['state'], 'verified')
        self.publish()
        self.assertEqual(len(count), 1)

    def test_missing_target_blob_never_verifies_matching_ref_and_marker(self):
        original = self.target.send
        def lose_blob(*args):
            original(*args)
            path, _ = self.target.targets['offline-ref']
            blob = self.target._git(path, 'ls-tree', self.pub.result_revision).split()[2].decode()
            (path / 'objects' / blob[:2] / blob[2:]).unlink()
        self.target.send = lose_blob
        self.assertEqual(self.publish()['state'], 'unknown')
        self.assertEqual(self.reconcile()['state'], 'unknown')

    def test_commit_is_serialized_with_existing_task_journal_writer(self):
        entered, release, writer_done = threading.Event(), threading.Event(), threading.Event()
        original = self.service.receipts.dispatch
        def pause(conn, *args, **kw):
            original(conn, *args, **kw)
            entered.set()
            self.assertTrue(release.wait(3))
        self.service.receipts.dispatch = pause
        def stop():
            self.write_task({**self.task, 'state': 'canceled', 'revision': 2})
            writer_done.set()
        with ThreadPoolExecutor(max_workers=2) as pool:
            published = pool.submit(self.publish)
            self.assertTrue(entered.wait(3))
            stopped = pool.submit(stop)
            self.assertFalse(writer_done.wait(.1))
            release.set()
            published.result(timeout=5)
            stopped.result(timeout=5)
        self.assertTrue(writer_done.is_set())
        self.assertEqual(self.row()['state'], 'verified')  # admitted before Stop, truthful result

    def test_worker_cannot_choose_identity_or_submit_test_exit(self):
        with self.assertRaisesRegex(ActionContractError, 'session_denied'):
            self.broker.deliver('author-token', 'review', self.pub)
        with self.assertRaisesRegex(ActionContractError, 'session_denied'):
            self.broker.tests('author-token', self.pub)
        with self.assertRaises(TypeError):
            self.broker.tests('test-token', self.pub, exit_code=0)
        with self.assertRaises(TypeError):
            self.broker.review('review-token', self.pub, reviewer=Identity('x','x','x','x'),
                               verdict='approved', blocking_findings=(), report=b'forged')

    def test_evidence_requires_delivery_and_immutable_review(self):
        p = replace(self.pub, artifact_sha256=self.kept.put(b'different artifact'), quality_ref=str(uuid4()))
        with self.assertRaises(Exception):
            self.broker.review('review-token', p, verdict='approved', blocking_findings=(), report=b'not inspected')
        with self.assertRaisesRegex(ActionContractError, 'immutable_conflict'):
            self.broker.review('review-token', self.pub, verdict='rejected', blocking_findings=('P1',), report=b'changed')

    def test_corrupted_log_and_artifact_are_denied(self):
        evidence = self.repo.quality(None, self.pub)
        for sha in (evidence.checks[0].log_sha256, self.pub.artifact_sha256):
            path = self.kept.root / 'objects' / sha
            old = path.read_bytes()
            path.chmod(0o600)
            path.write_bytes(b'substituted')
            with self.assertRaises(ActionContractError):
                self.publish()
            path.write_bytes(old)
            path.chmod(0o400)
        self.assertIsNone(self.head())

    def test_foreign_scope_symlink_and_rebound_operation_denied(self):
        with self.assertRaises(Exception):
            self.service.publish('foreign', 'dev', self.pub.operation_id)
        with self.assertRaisesRegex(ActionContractError, 'immutable_conflict'):
            self.repo.retain_operation(self.pub, replace(self.context, turn_id='other-turn'), self.intent)
        path = self.kept.root / 'objects' / self.pub.artifact_sha256
        other = self.kept.root / 'copied'
        other.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(other)
        with self.assertRaises(Exception):
            self.publish()
        self.assertIsNone(self.head())

    def test_failed_timeout_and_missing_checks_cannot_seal_or_dispatch(self):
        # Only the second is meant to run out of time: a busy machine can take over 0.1 s just to start Python.
        for command, limit, status in (((sys.executable, '-c', 'raise SystemExit(1)'), 30, 'failed'),
                                       ((sys.executable, '-c', 'import time;time.sleep(5)'), .1, 'timed_out')):
            p = replace(self.pub, quality_ref=str(uuid4()))
            self.broker.test_runner = LocalChecks({'unit': command}, timeout=limit)
            self.broker.deliver('test-token', 'test', p)
            checks = self.broker.tests('test-token', p)
            self.assertEqual(checks[0].status, status)
            self.broker.deliver('review-token', 'review', p)
            self.broker.review('review-token', p, verdict='approved', blocking_findings=(), report=b'inspected')
            with self.assertRaisesRegex(ActionContractError, 'check_not_passed'):
                self.broker.seal(p, author_token='author-token', review_tokens=('review-token',))
        self.assertIsNone(self.head())

    def test_large_output_is_kernel_bounded_and_not_passed(self):
        p = replace(self.pub, quality_ref=str(uuid4()))
        self.broker.test_runner = LocalChecks({'unit': (sys.executable, '-c',
            'import os; [os.write(1,b"x"*65536) for _ in range(1000)]')})
        self.broker.deliver('test-token', 'test', p)
        check = self.broker.tests('test-token', p)[0]
        self.assertNotEqual(check.exit_code, 0)
        self.assertLessEqual(len(self.kept.get(check.log_sha256)), 1024*1024)

    def test_zero_exit_after_output_limit_does_not_qualify(self):
        p = replace(self.pub, quality_ref=str(uuid4()))
        self.broker.test_runner = LocalChecks({'unit': (sys.executable, '-c',
            'import os\ntry:\n for i in range(1000): os.write(1,b"x"*65536)\nexcept OSError: pass')})
        self.broker.deliver('test-token', 'test', p)
        check = self.broker.tests('test-token', p)[0]
        self.assertEqual(check.exit_code, 0)
        self.assertEqual(check.status, 'output_limit')

    def test_same_actor_under_different_session_is_not_independent(self):
        p = replace(self.pub, quality_ref=str(uuid4()))
        self.identities['review-token'] = ('review', Identity('author', 'new-session', 'family-c', 'host-c'))
        self.broker.deliver('test-token', 'test', p)
        self.broker.tests('test-token', p)
        self.broker.deliver('review-token', 'review', p)
        self.broker.review('review-token', p, verdict='approved', blocking_findings=(), report=b'inspected')
        with self.assertRaisesRegex(ActionContractError, 'review_not_independent'):
            self.broker.seal(p, author_token='author-token', review_tokens=('review-token',))

    def test_producer_cannot_be_relabelled_with_another_qualified_author(self):
        self.identities['other-author'] = ('author', Identity('other', 'other-session', 'family-a', 'host-a'))
        with self.assertRaisesRegex(ActionContractError, 'immutable_conflict'):
            self.broker.submit('other-author', self.pub, self.kept.get(self.pub.artifact_sha256))
        with self.assertRaisesRegex(ActionContractError, 'producer_mismatch'):
            self.broker.seal(self.pub, author_token='other-author', review_tokens=('review-token',))
        self.task['artifact_sets'][-1]['authored_by'] = ['someone-else']
        self.write_task(self.task)
        with self.assertRaisesRegex(ActionContractError, 'task_producer_mismatch'):
            self.publish()

    def test_unqualified_installation_hook_returns_none_is_denied(self):
        self.repo.authenticate = lambda *args: None
        with self.assertRaisesRegex(ActionContractError, 'session_unqualified'):
            self.publish()
        self.assertIsNone(self.head())

    def prepare_draft(self, verified=True):
        from core.agent_publisher.local_draft import LocalDraftTarget
        if verified:
            self.assertEqual(self.publish()['state'], 'verified')
        original = self.pub
        raw = encoded({'git_operation_id': original.operation_id,
                       'git_request_sha256': original.request.arguments_sha256,
                       'title': 'Synthetic draft', 'body': 'Passed reviewed artifact only', 'draft': True})
        draft = replace(original, operation_id=str(uuid4()), quality_ref=str(uuid4()),
                        artifact_sha256=self.kept.put(raw), target='offline-draft', control_version='2:1')
        self.broker.test_runner = LocalChecks({'unit': (sys.executable, '-I', '-c',
            'import json,sys; d=json.load(sys.stdin); assert d["draft"] is True; print("checked draft")')})
        self.broker.submit('author-token', draft, raw)
        self.broker.deliver('test-token', 'test', draft)
        self.broker.tests('test-token', draft)
        self.broker.deliver('review-token', 'review', draft)
        self.broker.review('review-token', draft, verdict='approved', blocking_findings=(), report=b'Reviewed exact draft.')
        self.broker.seal(draft, author_token='author-token', review_tokens=('review-token',))
        self.write_task({**self.task, 'revision': 2, 'artifact_sets': [{'authored_by': ['author'],
                          'artifacts': [{'digest': 'sha256:' + draft.artifact_sha256}]}]})
        gid, proposal = str(uuid4()), str(uuid4())
        grant = replace(self.grant, grant_id=gid, proposal_id=proposal, approved_operation_id=draft.operation_id,
                        argument_digests=(draft.request.arguments_sha256,))
        with self.db() as conn:
            self.grants.issue(conn, grant)
        context = replace(self.context, grant_ids=(gid,))
        intent = EffectIntent(draft.operation_id, draft.request, grant_id=gid, proposal_id=proposal,
                              expected_target_version='absent')
        self.repo.retain_operation(draft, context, intent)
        objects = Retained(Path(self.tmp.name) / 'draft-target')
        target = LocalDraftTarget('offline-draft', objects, self.kept, self.repo, self.target, self.connect)
        service = Publisher(self.connect, self.repo, target, worker_id='draft-publisher')
        return draft, service, target

    def test_git_and_draft_have_separate_approved_receipts(self):
        draft, service, target = self.prepare_draft()
        git_row = self.row()
        pr = service.publish(*draft.scope)
        self.assertEqual(pr['state'], 'verified')
        self.assertNotEqual(pr['receipt_id'], git_row['receipt_id'])
        self.assertEqual(service.publish(*draft.scope), pr)
        with self.db() as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM guild.mc_action_receipts WHERE state='verified'")
            self.assertEqual(cur.fetchone()[0], 2)

    def test_draft_with_unverified_git_effect_never_creates_object(self):
        draft, service, target = self.prepare_draft(verified=False)
        self.assertEqual(service.publish(*draft.scope)['state'], 'unknown')
        self.assertEqual(list((target.objects.root / 'references').iterdir()), [])

    def test_draft_ack_loss_readback_does_not_repeat_git(self):
        draft, service, target = self.prepare_draft()
        original = target.send
        def lost(*args):
            original(*args)
            raise OSError('lost draft response')
        target.send = lost
        result = service.publish(*draft.scope)
        self.assertEqual(result['state'], 'verified')
        self.assertEqual(service.publish(*draft.scope), result)
        self.assertEqual(self.head().strip().decode(), self.pub.result_revision)

    def check_mutated_draft(self, value):
        draft, service, target = self.prepare_draft()
        original = target.send
        def mutate(*args):
            original(*args)
            row = json.loads(target.objects.resolve(draft.scope[:2], 'draft-object', draft.target))
            row['body']['draft'] = value
            sha = target.objects.put(encoded(row))
            key = hashlib.sha256(encoded([draft.scope[:2], 'draft-object', draft.target])).hexdigest()
            path = target.objects.root / 'references' / key
            path.chmod(0o600)
            path.write_text(sha)
        target.send = mutate
        self.assertEqual(service.publish(*draft.scope)['state'], 'unknown')
        self.assertEqual(service.reconcile(*draft.scope)['state'], 'unknown')

    def test_draft_mutated_body_with_matching_correlation_is_unknown(self):
        self.check_mutated_draft(False)

    def test_draft_json_integer_cannot_impersonate_boolean(self):
        self.check_mutated_draft(1)
