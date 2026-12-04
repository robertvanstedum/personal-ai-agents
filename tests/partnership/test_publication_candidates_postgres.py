"""Actual canonical task Journal + enrollment PG; synthetic qualifications only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

import tests.partnership.test_root_admission_postgres as fixture
from tests.partnership.test_root_admission_postgres import PostgresFixture, DSN
from core.agent_publisher.contracts import Publication, Check
from core.agent_publisher.enrolled import EnrolledAuthority, Policy, assignment, ROLES
from core.agent_publisher.retained import Retained, EvidenceBroker, encoded
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import ScopedControls, Command, Target
from services.partnership_tasks.auth import Binding, token_sha256
from services.partnership_tasks import contracts
from services.partnership_tasks.publication_candidates import PublicationCandidates, command_bytes, KIND
from services.partnership_tasks.journal import Plan, Refused


def passive_module():
    try:
        from services.partnership_tasks import agent_work_journal
        return agent_work_journal
    except ImportError:
        # Read-only exact root dependency snapshot, not an alternate implementation.
        path = Path(__file__).resolve().parents[2] / '_working/segment13/dependencies/agent_work_journal.py'
        spec = importlib.util.spec_from_file_location('candidate_passive_dependency', path)
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        return module


class Crash(BaseException): pass


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class CandidateTests(PostgresFixture, unittest.TestCase):
    migrations = (*fixture.RootAdmissionTests.migrations,
        'core/minimoi_actions/sql/007_installation_authority.sql',
        'core/minimoi_actions/sql/008_runtime_enrollment.sql',
        'core/minimoi_actions/sql/010_scoped_controls.sql')
    setUpBase = fixture.RootAdmissionTests.setUp

    def setUp(self):
        self.setUpBase()
        result = self.flow.transition(self.tid, 'working', evidence=[fixture.syn.ref('harness', 'synthetic-pickup')])
        self.assertEqual(result['outcome'], 'accepted', result)
        self.assign('holder', 'worker-a'); self.assign('verifier', 'codex')
        self.kept = Retained(self.tmp / 'retained')
        self.artifact = b'Synthetic candidate artifact'
        self.pin = EpochPin('candidate-' + str(uuid4()), 'dev', str(uuid4()))
        task = self.svc.get('task', self.tid, 'tok-principal')
        self.pub = Publication(str(uuid4()), 'principal', 'dev', self.pin.installation, self.pin.epoch,
            self.tid, f"{task['revision']}:{task['fence_generation']}", hashlib.sha256(self.artifact).hexdigest(),
            'base', 'result', 'synthetic-target', 'absent', str(uuid4()), ('unit',))
        self.policy = Policy('synthetic-policy', ('unit',), True, True)
        self.allowed = True; self.tokens = {}; self.issued = {}; self.subjects = {}
        self.enrollments = EnrollmentStore()
        with self.connect() as conn:
            InstallationAuthority().initialize(conn, self.pin); InstallationAuthority().activate(conn, self.pin)
            for role in ('publisher', 'author', 'test', 'review'):
                seat, ref = assignment(self.svc.journal, self.pub, role, 'personal', executing=True)
                subject = Subject('principal', self.tid, ROLES[role][0], 'runtime-' + role, 'boot-' + role,
                    seat, 'secret-session-' + role, 'run-' + role, 'dispatch-' + role, 1,
                    'synthetic-qualification-' + role, ref, self.policy.version, 'family-' + role, 'domain-' + role)
                self.issue(conn, role, subject)
        self.authority = EnrolledAuthority(self.connect, pin=self.pin, journal=self.svc.journal, retained=self.kept,
            data_scope='personal', policy=lambda conn,pub,mode:self.policy,
            qualified=lambda conn,pin,subject,mode:self.allowed,
            credentials=lambda mode:self.tokens['publisher'])
        self.broker_token = 'synthetic-dedicated-broker-token'
        self.svc.bindings._by_hash[token_sha256(self.broker_token)] = Binding('bind-pub-broker', 'mc', 'principal',
            'dev', 'platform', frozenset({'personal'}), frozenset({'personal'}), frozenset({KIND}), None, None)
        self.writer = PublicationCandidates(self.svc, self.authority, broker_token=self.broker_token, broker_binding_id='bind-pub-broker')
        self.broker = EvidenceBroker(self.kept, self.authority.resolve, None)
        self.broker.submit(self.tokens['author'], self.pub, self.artifact)
        self.raw = self.bytes()

    def assign(self, role, seat):
        task = self.svc.get('task', self.tid, 'tok-principal')
        self.flow.ok(fixture.syn.cmd('task.assign', 'task', self.tid, dict(role=role, seat=seat, reason='synthetic'),
                                    expected=task['revision']), 'tok-principal')

    def issue(self, conn, role, subject):
        issued = self.enrollments.issue(conn, self.pin, subject, expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))
        self.tokens[role] = issued.token; self.issued[role] = issued; self.subjects[role] = subject
        return issued

    def bytes(self, pub=None, original=None):
        return command_bytes(pub or self.pub, data_scope='personal', author_id=self.issued['author'].credential_id,
            original_author_id=original or self.issued['author'].credential_id, test_id=self.issued['test'].credential_id,
            reviewer_ids=(self.issued['review'].credential_id,))

    def record(self, raw=None):
        return self.svc.record_publication_candidate(self.writer, raw or self.raw,
            author_token=self.tokens['author'], test_token=self.tokens['test'], review_tokens=(self.tokens['review'],))

    def candidates(self):
        rows = self.svc.journal.entries()
        for row in rows:
            if row.get('kind') == KIND:
                self.assertEqual(contracts.errors('evidence', 'journal_entry', row), [], row)
        return [r for r in rows if r['t'] == 'completed' and r['kind'] == KIND]

    def test_candidate_before_tests_preserves_task_and_no_seal(self):
        path = self.svc.journal.root / 'tasks' / (self.tid + '.json'); before = path.read_bytes()
        answer = self.record(); self.assertEqual(answer['outcome'], 'accepted', answer)
        self.assertEqual(path.read_bytes(), before)
        row = self.candidates()[0]; candidate = row['publication_candidate']
        self.assertEqual(candidate['request_sha256'], self.pub.request.arguments_sha256)
        self.assertEqual(candidate['author_id'], self.issued['author'].credential_id)
        self.assertEqual(row['revisions'], {}); self.assertEqual(row['targets'], [])
        self.assertEqual(row['links']['task_id'], self.tid)
        for kind in ('tests', 'quality'):
            with self.assertRaises(Exception): self.kept.resolve(self.pub.scope[:2], kind, self.pub.quality_ref)
        raw = (self.svc.journal.root / 'journal/journal.jsonl').read_bytes()
        for secret in (self.broker_token, *self.tokens.values(), *(s.session_key for s in self.subjects.values())):
            self.assertNotIn(secret.encode(), raw)

    def test_concurrent_and_exact_replay_one_candidate(self):
        with ThreadPoolExecutor(2) as pool: answers = list(pool.map(lambda _:self.record(), range(2)))
        self.assertEqual({r['outcome'] for r in answers}, {'accepted'})
        self.assertEqual(len({r['receipt_id'] for r in answers}), 1); self.assertEqual(len(self.candidates()), 1)

    def test_changed_manifest_same_operation_rejected(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        changed = self.bytes(replace(self.pub, target_version='changed'))
        self.assertEqual(self.record(changed)['code'], 'command_id_reused')

    def test_noncanonical_bytes_and_generic_submit_refused(self):
        with self.assertRaises(Refused): self.record(json.dumps(json.loads(self.raw), indent=2).encode())
        self.assertEqual(self.svc.submit(json.loads(self.raw), self.broker_token)['code'], 'trusted_candidate_writer_required')
        self.assertEqual(self.svc.submit(json.loads(self.raw), 'tok-principal')['code'], 'trusted_candidate_writer_required')
        self.assertEqual(self.candidates(), [])

    def test_unrelated_empty_plan_still_rejected(self):
        with self.assertRaises(ValueError): self.svc.journal.run('ordinary-empty', 'sha256:x', lambda:Plan([], 1, 'task.assign'))
        with self.assertRaises(ValueError): self.svc.journal.run('forged-candidate', 'sha256:x', lambda:Plan([], 1, KIND))

    def test_forged_public_id_not_authentication(self):
        doc = json.loads(self.raw); doc['payload']['author_id'] = str(uuid4())
        raw = command_bytes(self.pub, data_scope='personal', author_id=doc['payload']['author_id'],
            original_author_id=self.issued['author'].credential_id, test_id=self.issued['test'].credential_id,
            reviewer_ids=(self.issued['review'].credential_id,))
        self.assertEqual(self.record(raw)['code'], 'publication_candidate_credential_changed')
        self.tokens['author'] = self.issued['author'].credential_id
        self.assertEqual(self.record()['code'], 'enrollment_not_authenticated')

    def test_expired_original_author_still_allows_exact_receipt(self):
        first = self.record(); self.assertEqual(first['outcome'], 'accepted')
        with self.connect() as conn: self.enrollments.revoke(conn, self.pin, self.issued['author'].credential_id)
        second = self.record(); self.assertEqual(second['receipt_id'], first['receipt_id'])
        self.assertTrue(second['replayed']); self.assertEqual(len(self.candidates()), 1)

    def test_current_broker_revoke_blocks_replay(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        with self.connect() as conn: self.enrollments.revoke(conn, self.pin, self.issued['publisher'].credential_id)
        self.assertEqual(self.record()['code'], 'enrollment_not_authenticated')

    def test_binding_revoked_blocks_replay(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        key = token_sha256(self.broker_token)
        self.svc.bindings._by_hash[key] = replace(self.svc.bindings._by_hash[key], revoked_at='2026-01-01T00:00:00Z')
        with self.assertRaisesRegex(Refused, 'broker_refused'): self.record()

    def test_new_candidate_rejects_revoked_author_and_policy(self):
        self.allowed = False
        self.assertEqual(self.record()['code'], 'publisher_runtime_unqualified')
        self.allowed = True
        with self.connect() as conn: self.enrollments.revoke(conn, self.pin, self.issued['author'].credential_id)
        self.assertEqual(self.record()['code'], 'enrollment_not_authenticated')
        self.assertEqual(self.candidates(), [])

    def test_stop_and_task_assignment_fence_new_candidate(self):
        with self.connect() as conn:
            ScopedControls().command(conn, self.pin, 'principal', Command(str(uuid4()), Target('task', self.tid), 'stop', 0, 'owner', '1'))
        self.assertEqual(self.record()['code'], 'scoped_control_stopped')
        self.assign('holder', 'cos')
        self.assertEqual(self.record()['code'], 'publisher_task_fenced')

    def test_stale_epoch_quarantine_and_scope_refused(self):
        with self.connect() as conn:
            with conn.cursor() as cur: cur.execute('UPDATE guild.mc_installations SET active=false WHERE installation=%s', (self.pin.installation,))
        self.assertEqual(self.record()['code'], 'installation_quarantined')
        with self.connect() as conn:
            InstallationAuthority().rotate(conn, self.pin, EpochPin(self.pin.installation, 'dev', str(uuid4())))
        self.assertEqual(self.record()['code'], 'installation_epoch_stale')
        with self.assertRaises(Refused): self.record(self.bytes(replace(self.pub, principal_id='foreign')))

    def test_missing_or_forged_original_producer_refused(self):
        original = self.kept.resolve
        def forged(scope, kind, reference):
            value = original(scope, kind, reference)
            if kind == 'producer':
                row = json.loads(value); row['session'] = str(uuid4()); return encoded(row)
            return value
        with patch.object(self.kept, 'resolve', forged):
            answer = self.record()
        self.assertEqual(answer['outcome'], 'refused'); self.assertEqual(self.candidates(), [])

    def test_crash_after_intent_recovers_without_reauthorizing_author(self):
        original = self.svc.journal._append
        def crash(row):
            result = original(row)
            if row['t'] == 'intent' and row['kind'] == KIND: raise Crash()
            return result
        with patch.object(self.svc.journal, '_append', crash), self.assertRaises(Crash): self.record()
        # Passive raw stream sees no committed candidate; no recovery is triggered.
        rows = [json.loads(line) for line in (self.svc.journal.root / 'journal/journal.jsonl').read_text().splitlines()]
        self.assertEqual(sum(r['t']=='completed' and r['kind']==KIND for r in rows), 0)
        stream = self.svc.journal.root / 'journal/journal.jsonl'
        before = stream.read_bytes(); passive = passive_module()
        with self.assertRaisesRegex(passive.Unavailable, 'journal_needs_recovery'):
            passive.PassiveJournal(self.svc.journal.root).read()
        self.assertEqual(stream.read_bytes(), before)
        with self.connect() as conn: self.enrollments.revoke(conn, self.pin, self.issued['author'].credential_id)
        self.svc.journal._reset_view()
        result = self.record()
        self.assertEqual(result['outcome'], 'accepted', result); self.assertTrue(result['replayed'])
        self.assertEqual(len(self.candidates()), 1); self.assertTrue(self.candidates()[0]['recovered'])

    def test_duplicate_reviewer_ids_and_large_input_refused(self):
        with self.assertRaises(Refused):
            command_bytes(self.pub, data_scope='personal', author_id=self.issued['author'].credential_id,
                original_author_id=self.issued['author'].credential_id, test_id=self.issued['test'].credential_id,
                reviewer_ids=(self.issued['review'].credential_id,)*2)
        with self.assertRaises(Refused): self.record(b' ' * 32769)

    def test_failed_tests_retain_same_canonical_candidate(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        class Failed:
            def run(inner, pub, artifact, who, kept):
                return (Check('unit', pub.artifact_sha256, kept.put(b'environment'), kept.put(b'failed log'),
                              ('synthetic-check',), 1, 'failed', who),)
        self.broker.test_runner = Failed()
        self.broker.deliver(self.tokens['test'], 'test', self.pub)
        self.assertEqual(self.broker.tests(self.tokens['test'], self.pub)[0].status, 'failed')
        self.assertEqual(len(self.candidates()), 1)

    def test_expiry_during_qualification_row_wait_refuses_replay(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '1 second' WHERE credential_id=%s",
                        (self.issued['publisher'].credential_id,))
        blocker = self.connect(); entered = threading.Event()
        try:
            with blocker.cursor() as cur:
                cur.execute('SELECT 1 FROM guild.mc_runtime_enrollments WHERE credential_id=%s FOR UPDATE',
                            (self.issued['review'].credential_id,))
            def qualified(conn, pin, subject, mode):
                entered.set()
                with conn.cursor() as cur:
                    cur.execute('SELECT 1 FROM guild.mc_runtime_enrollments WHERE credential_id=%s FOR UPDATE',
                                (self.issued['review'].credential_id,))
                return True
            with patch.object(self.authority, 'qualified', qualified), ThreadPoolExecutor(1) as pool:
                result = pool.submit(self.record)
                self.assertTrue(entered.wait(2)); self.assertFalse(result.done())
                with blocker.cursor() as cur: cur.execute('SELECT pg_sleep(1.1)')
                blocker.commit()
                self.assertEqual(result.result(3)['code'], 'enrollment_not_authenticated')
            self.assertEqual(len(self.candidates()), 1)
        finally: blocker.close()

    def test_adoption_retains_revoked_original_public_identity(self):
        old = self.issued['author'].credential_id
        subject = replace(self.subjects['author'], session_key='fresh-author-session', run_id='fresh-author-run')
        with self.connect() as conn:
            self.enrollments.revoke(conn, self.pin, old)
            self.issue(conn, 'author', subject)
        self.pub = replace(self.pub, operation_id=str(uuid4()), quality_ref=str(uuid4()))
        self.broker.deliver(self.tokens['author'], 'author', self.pub)
        self.broker.adopt(self.tokens['author'], self.pub, report=b'Synthetic same-actor adoption')
        raw = self.bytes(original=old)
        result = self.record(raw)
        self.assertEqual(result['outcome'], 'accepted', result)
        evidence = self.candidates()[0]['publication_candidate']
        self.assertEqual(evidence['original_author_id'], old)
        self.assertEqual(evidence['author_id'], self.issued['author'].credential_id)

    def test_lost_response_after_completed_reuses_original_receipt(self):
        original = self.svc.journal._append
        def crash(row):
            result = original(row)
            if row['t'] == 'completed' and row['kind'] == KIND: raise Crash()
            return result
        with patch.object(self.svc.journal, '_append', crash), self.assertRaises(Crash): self.record()
        self.svc.journal._reset_view()
        result = self.record()
        self.assertEqual(result['outcome'], 'accepted', result)
        self.assertTrue(result['replayed']); self.assertEqual(len(self.candidates()), 1)

    def test_strict_journal_schema_only_allows_typed_candidate_zero_writes(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        rows = [r for r in self.svc.journal.entries() if r.get('kind') == KIND]
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertEqual(contracts.errors('evidence', 'journal_entry', row), [])
            for changed in (dict(row, surprise=True), dict(row, kind='task.assign')):
                self.assertTrue(contracts.errors('evidence', 'journal_entry', changed))
            absent = deepcopy(row)
            evidence = absent['evidence'] if row['t'] == 'intent' else absent
            del evidence['publication_candidate']
            self.assertTrue(contracts.errors('evidence', 'journal_entry', absent))
            unknown = deepcopy(row)
            evidence = unknown['evidence'] if row['t'] == 'intent' else unknown
            evidence['publication_candidate']['surprise'] = True
            self.assertTrue(contracts.errors('evidence', 'journal_entry', unknown))
            if row['t'] == 'intent':
                added = dict(row, writes=[dict(path='tasks/test.json', before=None, record={})])
            else:
                added = dict(row, targets=['tasks/test.json'])
            self.assertTrue(contracts.errors('evidence', 'journal_entry', added))

    def test_actual_passive_snapshot_reads_only_completed_candidate(self):
        self.assertEqual(self.record()['outcome'], 'accepted')
        stream = self.svc.journal.root / 'journal/journal.jsonl'; before = stream.read_bytes()
        docs, events = passive_module().PassiveJournal(self.svc.journal.root).read()
        candidates = [r for r in events if r['kind'] == KIND]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(contracts.errors('evidence', 'journal_entry', candidates[0]), [])
        self.assertEqual(candidates[0]['publication_candidate']['publication']['operation_id'], self.pub.operation_id)
        self.assertEqual(docs['tasks/' + self.tid + '.json']['revision'], int(self.pub.control_version.split(':')[0]))
        self.assertEqual(stream.read_bytes(), before)

    def test_final_review_delay_crossing_author_expiry_refuses_new_intent(self):
        author_id = self.issued['author'].credential_id
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '2 seconds' WHERE credential_id=%s",
                        (author_id,))
        calls = []
        def qualified(conn, pin, subject, mode):
            if subject.role == 'reviewer':
                calls.append(subject.role)
                if len(calls) == 2:
                    # Author passed its final sequential check already. Force the
                    # later review callback to return just AFTER author expiry.
                    with conn.cursor() as cur:
                        cur.execute("SELECT pg_sleep(GREATEST(0,extract(epoch FROM expires_at-clock_timestamp()))+0.05) FROM guild.mc_runtime_enrollments WHERE credential_id=%s",
                                    (author_id,))
            return True
        before = (self.svc.journal.root / 'journal/journal.jsonl').read_bytes()
        with patch.object(self.authority, 'qualified', qualified):
            result = self.record()
        self.assertEqual(len(calls), 2)
        self.assertEqual(result['outcome'], 'refused', result)
        self.assertEqual(result['code'], 'publication_candidate_credential_expired')
        self.assertEqual((self.svc.journal.root / 'journal/journal.jsonl').read_bytes(), before)
        self.assertEqual(self.candidates(), [])

    def test_common_expiry_snapshot_reads_already_locked_complete_set(self):
        observed = []; original = self.writer._live_credentials
        def inspect(conn, pub, ids):
            ids = tuple(ids); observed.append(set(ids))
            return original(conn, pub, ids)
        with patch.object(self.writer, '_live_credentials', inspect):
            self.assertEqual(self.record()['outcome'], 'accepted')
            self.assertEqual(self.record()['outcome'], 'accepted')
        self.assertEqual(observed, [set(v.credential_id for v in self.issued.values()),
                                    {self.issued['publisher'].credential_id}])
