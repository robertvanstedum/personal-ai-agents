"""Owner-question resume chain on real PostgreSQL and the real Journal.

park -> owner answer -> resume request -> prepare -> canonical ACK -> activation
-> fresh claim (continuation) -> result, with the actual executor-admission
resolver, credential file, enrollment, policy and qualification, the actual
directory-backed ACK writer and the actual parking operator. Synthetic: the
process Engine (no Linux/Docker) and the continuation verifier (no qualified
runtime consumer exists yet). Nothing here is staging or provider evidence.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4
import json
import unittest

import test_executor_admission_postgres as executor_fixture
import test_scoped_execution_postgres as scoped_fixture
from postgres_fixture_support import DSN, PostgresFixture
from core.canonical_json import digest
from core.mc_delegation_dispatcher.question_parking import CanonicalQuestions, operation_id, reservation_identity
from core.mc_delegation_dispatcher.store import DispatcherStore, AuthorityRefused
from core.minimoi_actions.agent_directory import AgentDirectory, Card, InstalledRoute
from services.partnership_tasks.question_ack import AckWriter
from services.partnership_tasks.question_service import QuestionService
from services.partnership_tasks.http_api import create_app
from services.partnership_tasks.auth import token_sha256
from tests.partnership.test_http_api import KEY, Spend, OwnerClient, bearer
from tests.partnership.test_question_ack_postgres import cleanup_directory_fixture
from tests.partnership import test_owner_questions_postgres as owner_questions

RUNNER = 'host-a:runner'
CONTINUATION_KEYS = {'schema', 'operation_id', 'question_id', 'answer_id', 'answer_digest', 'intent_digest', 'content'}


def verify_continuation(continuation):
    """TEST ONLY shape check standing in for a qualified runtime's continuation route."""
    return (type(continuation) is dict and set(continuation) == CONTINUATION_KEYS
            and continuation['schema'] == 'dispatcher.question_continuation/1'
            and set(continuation['content']) == {'text', 'choice'})


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class QuestionResumeChainTests(PostgresFixture, unittest.TestCase):
    base = executor_fixture.ExecutorAdmissionTests
    # The scoped fixture re-runs migrations[-1] (dispatcher cutover) in setUp: keep it last.
    migrations = (*executor_fixture.ExecutorAdmissionTests.migrations[:-1],
                  'core/mc_delegation_dispatcher/sql/006_owner_question_hold.sql',
                  'core/minimoi_actions/sql/011_agent_directory.sql',
                  executor_fixture.ExecutorAdmissionTests.migrations[-1])

    @classmethod
    def tearDownClass(cls):
        cleanup_directory_fixture(cls)

    # Owner-question helpers act on self.tid / self.qid / self.questions / self.http.
    task = owner_questions.OwnerQuestionTests.task
    question = owner_questions.OwnerQuestionTests.question
    open = owner_questions.OwnerQuestionTests.open
    body = owner_questions.OwnerQuestionTests.body
    post = owner_questions.OwnerQuestionTests.post
    answer = owner_questions.OwnerQuestionTests.answer

    # Borrowed fixture methods (composition, so the base class's own tests are not re-run here).
    tearDown = executor_fixture.ExecutorAdmissionTests.tearDown
    sql = executor_fixture.ExecutorAdmissionTests.sql
    request = executor_fixture.ExecutorAdmissionTests.request
    send = executor_fixture.ExecutorAdmissionTests.send
    private = executor_fixture.ExecutorAdmissionTests.private
    make = executor_fixture.ExecutorAdmissionTests.make
    issue = executor_fixture.ExecutorAdmissionTests.issue
    db_now = scoped_fixture.ScopedDispatcherTests.db_now

    def result(self, env, **kwargs):
        from test_cards_postgres import Cards
        return Cards.result(self, env, **kwargs)

    def setUp(self):
        from tests.partnership import synth
        def promoted(flow, n='0001', lead='mc'):
            # A task promoted from a platform-recorded MC-floor turn, as owner questions require.
            sid, iid, rqid, tid = ('SE-chain-' + n, 'IN-chain-' + n, 'RQ-chain-' + n, 'TK-chain-' + n)
            flow.ok(synth.cmd('source_event.record', 'source_event', sid,
                dict(source=dict(store='mc-floor', id='conversation-chain:turn-1', position=1),
                     content='Synthetic owner intent', correction_of=None)), 'tok-platform')
            flow.interpret(iid, [sid], 'Synthetic result');flow.adopt(iid)
            flow.request(rqid, sid, 'Synthetic owner intent', iid=iid);flow.promote(rqid, tid, lead=lead, holder=lead)
            return tid
        with patch.object(synth.Flow, 'promoted_task', promoted):
            executor_fixture.ExecutorAdmissionTests.setUp(self)
        self.executor = self.make(continuation_verifier=verify_continuation)
        self.questions = QuestionService(self.svc, self.connect, pin=self.pin, principal='principal', owner_seat='principal')
        app = create_app(self.svc, owner_key=KEY, owner_env='test', owner_subject='owner:1', spend=Spend(),
                         owner_questions=self.questions)
        self.http = OwnerClient(app.test_client())
        self.qid = 'Q-' + str(uuid4())

    # -- composition -------------------------------------------------------

    def minutes_store(self):
        routes = dict(scoped_fixture.AUTH.routes)
        routes['fakework'] = replace(routes['fakework'], unit='minutes')
        return DispatcherStore.enrolled(self.connect, scope_adapter=self.executor.scope, principal='principal',
                                        environment='dev', authority=replace(scoped_fixture.AUTH, routes=routes),
                                        grants=scoped_fixture.GRANTS)

    def claimed_item(self):
        from test_cards_postgres import CAPS, facts
        self.issue()
        scope = self.executor.scope
        self.store = DispatcherStore.enrolled(self.connect, scope_adapter=scope, principal='principal', environment='dev',
                                              authority=scoped_fixture.AUTH, grants=scoped_fixture.GRANTS)
        self.port.store = self.store;self.scope = scope
        scope.activate(self.connect);self.request();self.assertEqual(self.send(), 'acknowledged')
        self.store.heartbeat(RUNNER, 'online', CAPS, protocol=2, facts=facts(RUNNER))
        claim = self.store.claim(RUNNER, CAPS, protocol=2, claim_id=str(uuid4()), held=[])
        self.assertEqual(claim['state'], 'claimed', claim)
        rid = claim['envelope']['request_id']
        # Synthetic minute route only; no paid provider or qualification is installed.
        self.sql("UPDATE guild.mc_delegation_reservations SET unit='minutes'")
        self.sql("""UPDATE guild.mc_delegations SET reservation=jsonb_set(reservation,'{unit}','"minutes"'),
            checkpoint=%s::jsonb WHERE request_id=%s""",
                 (json.dumps(dict(name='safe-checkpoint', digest='sha256:' + 'd' * 64)), rid))
        self.store = self.minutes_store();self.port.store = self.store
        return rid

    def parked(self):
        from test_operator import Operator, Store, Engine, Clock, Profile, contracts, qualified
        from services.agent_executor_operator.question_parking import ParkingObserver
        rid = self.claimed_item()
        with self.store._tx() as cur:row = self.store._item(cur, rid)
        profile = Profile('principal', 'synthetic-repo', 'a' * 40, 'sha256:' + '1' * 64, 'sha256:' + '2' * 64,
                          'sha256:' + '3' * 64, 'sha256:' + '4' * 64, 'sha256:' + '5' * 64, 'synthetic-checkout',
                          'synthetic-worker-auth', 'synthetic-relay')
        clock = Clock(str(uuid4()));c = contracts()
        op = Operator(contracts=c, store=Store(self.tmp.resolve() / 'physical'), engine=Engine(self.tmp / 'engine.sqlite'),
                      profiles=(profile,), qualification=qualified, clock=clock, operator_id='synthetic-operator')
        op._watchdog_ready = lambda: None   # synthetic Engine: no watchdog/process/Linux qualification claimed
        intent = c.LaunchIntent(str(uuid4()), str(row['request_id']), row['generation'], 'principal', 'dev',
                                profile.profile_id, profile.digest, profile.repository_id, profile.commit, 'Synthetic brief',
                                (clock.now() + timedelta(seconds=20)).isoformat(), 10000, 1024)
        permit = c.Permit(intent.request_id, intent.generation, (clock.now() + timedelta(seconds=8)).isoformat(),
                          clock.now().isoformat())
        op.launch(intent, permit)
        observer = ParkingObserver(op);self.store.configure_question_parking(observer)
        self.open()
        park = self.question()['park_operation_id']
        self.assertEqual(self.store.begin_question_park(park)['state'], 'parking')
        op.terminate(intent, 'authority')
        self.store.park_question(park, observer.read(intent))
        return rid

    def ack_writer(self):
        """Actual directory seat/session/card for the dedicated platform writer binding."""
        token = 'tok-platform';old = self.svc.bindings._by_hash[token_sha256(token)]
        b = replace(old, operations=old.operations | {'task.question_ack'})
        self.svc.bindings._by_hash[token_sha256(token)] = b
        route = InstalledRoute('local', 'ack', ('task',), ('task.question_ack',), (('task', 'task.question_ack'),))
        directory = AgentDirectory((route,))
        card = Card('ACK writer', 'platform', 'managed_session', 'local', 'ack', 'host-ack', ('task',),
                    ('task.question_ack',), ('personal',))
        runtime = 'ack-' + uuid4().hex;session_key = 'session-' + uuid4().hex
        with self.connect() as conn:
            directory.put_card(conn, self.pin, 'principal', b.seat, card, request_id=str(uuid4()), expected_version=0)
            with conn.cursor() as cur:
                cur.execute('SELECT clock_timestamp()');now = cur.fetchone()[0]
            issued = directory.enroll(conn, self.pin, 'principal', b.seat, 1, session_id=str(uuid4()), runtime_id=runtime,
                                      instance_id='instance', session_key=session_key, host_reference='host-ack',
                                      expires_at=now + timedelta(minutes=5))
        self.questions._ack_writer = AckWriter(directory, token, b.binding_id, issued.identity.enrollment_session_id,
                                               issued.token, b.seat, 1, runtime, 'instance', session_key)
        self.questions._ack_bridge = self.store._questions()
        return issued

    def resume_requested(self):
        rid = self.parked()
        self.answer()
        r = self.post('resume', self.body('resume'));self.assertEqual(r.status_code, 200, r.json)
        return rid, r.json['operation_id']

    def prepared(self):
        rid, op = self.resume_requested()
        receipt = self.store.prepare_question_resume(op)
        self.assertEqual(receipt['kind'], 'question_resume_prepare')
        return rid, op, receipt

    def acked(self):
        rid, op, receipt = self.prepared();self.ack_writer()
        result = self.questions.complete_bridge(self.qid, op)
        self.assertEqual(result['outcome'], 'accepted', result)
        return rid, op, receipt, result

    def activated(self):
        rid, op, receipt, ack = self.acked()
        activation = self.store.activate_question_resume(op)
        self.assertEqual(activation['kind'], 'question_resume_activate')
        return rid, op, activation

    def fresh_claim(self):
        from test_cards_postgres import CAPS, facts
        self.store.heartbeat(RUNNER, 'online', CAPS, protocol=2, facts=facts(RUNNER))
        return self.store.claim(RUNNER, CAPS, protocol=2, claim_id=str(uuid4()), held=[])

    def item(self, rid):
        with self.store._tx() as cur:return self.store._item(cur, rid)

    def events(self, kind, rid=None):
        return self.sql('SELECT * FROM guild.mc_delegation_events WHERE kind=%s' + (' AND item_id=%s' if rid else ''),
                        (kind, rid) if rid else (kind,))

    def stop_task(self):
        return scoped_fixture.ScopedDispatcherTests.stop(self)

    # -- the chain ----------------------------------------------------------

    def test_full_chain_prepare_ack_activate_fresh_claim_result(self):
        rid, op, receipt, ack = self.acked()
        task = self.task();q = self.question()
        self.assertEqual(task['state'], 'submitted');self.assertIsNone(task['active_question_ref'])
        self.assertEqual(task['pending_question_resume'],
                         dict(operation_id=op, prepare_receipt_digest=receipt['digest']))
        self.assertEqual(q['state'], 'resumed')
        self.assertEqual(q['resume_ack']['prepare_receipt_digest'], receipt['digest'])
        self.assertEqual((q['resume_ack']['target_revision'], q['resume_ack']['target_fence']),
                         (receipt['context']['target_revision'], receipt['context']['target_fence']))
        # ACK is exactly once: the same command replays its Journal receipt.
        again = self.questions.complete_bridge(self.qid, op)
        self.assertEqual(again['outcome'], 'accepted');self.assertTrue(again.get('replayed'))
        before = self.item(rid)
        self.assertEqual(before['facts']['owner_question']['phase'], 'resume_pending');self.assertIsNone(before['lease_until'])
        activation = self.store.activate_question_resume(op)
        self.assertEqual(self.store.activate_question_resume(op), activation)
        ready = self.item(rid)
        self.assertEqual(ready['state'], 'queued');self.assertEqual(ready['generation'], before['generation'] + 1)
        self.assertIsNone(ready['lease_until'])
        claim = self.fresh_claim()
        self.assertEqual(claim['state'], 'claimed', claim)
        self.assertEqual(claim['envelope']['request_id'], rid)
        self.assertEqual(claim['resume_from'], before['checkpoint'])
        cont = claim['continuation']
        self.assertEqual(cont['schema'], 'dispatcher.question_execution/1')
        self.assertEqual(cont['input']['content']['text'], 'Owner chooses A')
        self.assertEqual((cont['prepare_receipt_digest'], cont['activation_digest']),
                         (receipt['digest'], activation['digest']))
        running = self.item(rid)
        self.assertEqual(running['state'], 'claimed');self.assertIsNotNone(running['lease_until'])
        # One reservation, never charged again: the claim only stamps its generation on it.
        drop = ('generation', 'held', 'accounted')
        self.assertEqual({k: v for k, v in running['reservation'].items() if k not in drop},
                         {k: v for k, v in before['reservation'].items() if k not in drop})
        result = self.result(claim['envelope'], runner=RUNNER, unit='minutes', amount=0.01)
        self.assertNotEqual(result.get('state'), 'refused', result)
        self.assertEqual(self.item(rid)['state'], 'completed')

    def test_ack_refused_without_locked_writer_and_canonical_unchanged(self):
        rid, op, receipt = self.prepared()
        task, q = self.task(), self.question()
        with self.assertRaisesRegex(Exception, 'question_bridge_unavailable'):
            self.questions.complete_bridge(self.qid, op)
        self.assertEqual((self.task(), self.question()), (task, q))

    def test_revoked_writer_session_refuses_ack_without_canonical_change(self):
        rid, op, receipt = self.prepared()
        issued = self.ack_writer();task, q = self.task(), self.question()
        with self.connect() as conn:
            self.questions._ack_writer.directory.revoke(conn, self.pin, 'principal', issued.identity.enrollment_session_id)
        result = self.questions.complete_bridge(self.qid, op)
        self.assertEqual(result['outcome'], 'refused', result)
        self.assertEqual((self.task(), self.question()), (task, q))
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_pending')

    def test_stop_after_ack_blocks_activation_and_claim(self):
        rid, op, receipt, ack = self.acked()
        self.stop_task()
        with self.assertRaisesRegex((ValueError, Exception), 'scoped_control|stopped'):
            self.store.activate_question_resume(op)
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_pending')
        claim = self.fresh_claim()
        self.assertNotEqual((claim or {}).get('state'), 'claimed', claim)

    def test_item_stop_after_activation_never_starts(self):
        rid, op, activation = self.activated()
        self.assertIn(self.store.stop(self.item(rid)['job_id']), ('requested', 'confirmed'))
        claim = self.fresh_claim()
        self.assertNotEqual((claim or {}).get('state'), 'claimed', claim)
        self.assertIsNone(self.item(rid)['lease_until'])

    def test_deadline_passed_refuses_activation(self):
        rid, op, receipt, ack = self.acked()
        self.sql("UPDATE guild.mc_delegations SET deadline=clock_timestamp()-interval '1 second' WHERE request_id=%s", (rid,))
        with self.assertRaisesRegex(ValueError, 'stopped_or_expired|deadline'):
            self.store.activate_question_resume(op)

    def test_executor_credential_revoked_refuses_activation(self):
        from core.minimoi_actions.enrollment import EnrollmentStore
        rid, op, receipt, ack = self.acked()
        data = json.loads(Path(self.mapping.credential_path).read_text())
        with self.connect() as conn:EnrollmentStore().revoke(conn, self.pin, data['credential_id'])
        with self.assertRaisesRegex(Exception, 'enrollment'):
            self.store.activate_question_resume(op)
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_pending')

    def test_conflicting_answer_after_ack_blocks_activation(self):
        rid, op, receipt, ack = self.acked()
        r = self.post('answer', self.body(text='A different owner choice'))
        self.assertEqual(r.json['disposition'], 'conflicting', r.json)
        self.assertEqual(self.question()['state'], 'conflicted')
        with self.assertRaisesRegex(ValueError, 'question'):
            self.store.activate_question_resume(op)
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_pending')

    def test_conflicting_answer_after_activation_blocks_fresh_claim(self):
        rid, op, activation = self.activated()
        r = self.post('answer', self.body(text='A different owner choice'))
        self.assertEqual(r.json['disposition'], 'conflicting', r.json)
        claim = self.fresh_claim()
        self.assertNotEqual((claim or {}).get('state'), 'claimed', claim)
        self.assertIsNone(self.item(rid)['lease_until'])

    def test_two_concurrent_claimants_one_lease(self):
        rid, op, activation = self.activated()
        from test_cards_postgres import CAPS, facts
        self.store.heartbeat(RUNNER, 'online', CAPS, protocol=2, facts=facts(RUNNER))
        def claim(_):
            return self.store.claim(RUNNER, CAPS, protocol=2, claim_id=str(uuid4()), held=[])
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(claim, range(2)))
        claimed = [r for r in results if (r or {}).get('state') == 'claimed']
        self.assertEqual(len(claimed), 1, results)
        self.assertEqual(len(self.events('item.claimed', rid)), 2)   # original claim + one fresh claim

    def test_midnight_between_activation_and_fresh_claim_moves_remainder_once(self):
        rid, op, activation = self.activated()
        before = self.item(rid)['reservation']
        # Disposable fixture clock setup only: put the activation's day one day back.
        self.sql("UPDATE guild.mc_delegation_reservations SET day=day-1")
        oldday = self.sql("SELECT ((clock_timestamp() AT TIME ZONE 'America/Chicago')::date-1)::text AS day")[0]['day']
        self.sql('UPDATE guild.mc_delegations SET reservation=%s::jsonb WHERE request_id=%s',
                 (json.dumps(dict(before, day=oldday)), rid))
        claim = self.fresh_claim()
        self.assertEqual(claim['state'], 'claimed', claim)
        res = self.item(rid)['reservation']
        self.assertNotEqual(res['day'], oldday);self.assertEqual(res['origin_day'], oldday)
        self.assertEqual(len(self.events('reservation.question_day_transfer', rid)), 1)
        rows = {str(r['day']): r for r in self.sql('SELECT day,reserved FROM guild.mc_delegation_reservations')}
        self.assertEqual(float(rows[res['day']]['reserved']), float(before['reserved']))

    def test_route_lock_wait_across_midnight_lands_on_current_day(self):
        rid, op, receipt = self.prepared()
        parking = self.store._questions()
        with self.store._tx() as cur:
            row = self.store._item(cur, rid)
            cur.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Chicago')::date AS d");today = cur.fetchone()['d']
            yesterday, tomorrow = str(today - timedelta(days=1)), str(today + timedelta(days=1))
            cur.execute("UPDATE guild.mc_delegation_reservations SET day=day-1")
            row['reservation'] = dict(row['reservation'], day=yesterday)
            cur.execute('UPDATE guild.mc_delegations SET reservation=%s::jsonb WHERE request_id=%s',
                        (json.dumps(row['reservation']), rid))
            # First read before the route lock says "today"; the read under the lock says "tomorrow".
            with patch.object(type(parking), '_chicago_day', side_effect=[str(today), tomorrow]):
                parking._roll_day(cur, row)
            self.assertEqual(row['reservation']['day'], tomorrow)
            self.assertEqual(row['reservation']['origin_day'], yesterday)
            cur.execute('SELECT day::text AS day,reserved FROM guild.mc_delegation_reservations ORDER BY day')
            days = {r['day']: r['reserved'] for r in cur.fetchall()}
            self.assertNotIn(str(today), days)

    def test_closed_question_pointer_on_terminal_task_is_history_not_a_hold(self):
        from tests.partnership import synth
        rid = self.parked()
        with self.store._tx() as cur:
            self.assertTrue(self.store._canonical_question_hold(cur, self.store._item(cur, rid)))
        r = self.flow.transition(self.tid, 'failed', reason='Known failure', evidence=[synth.ref('harness', 'failure')])
        self.assertEqual(r['outcome'], 'accepted', r)
        # A terminal task keeps its pointer; the question is closed. That is provenance, not a live hold.
        self.assertEqual(self.task()['active_question_ref'], self.qid)
        self.assertEqual(self.question()['state'], 'closed')
        with self.store._tx() as cur:
            self.assertFalse(self.store._canonical_question_hold(cur, self.store._item(cur, rid)))

    def test_damaged_question_record_stays_a_hold_for_its_item_only(self):
        rid = self.parked()
        with self.store._tx() as cur:
            item = self.store._item(cur, rid)
            with patch.object(type(self.executor.scope), 'question_hold', side_effect=ValueError('dispatcher_question_invalid')):
                hold = self.store._canonical_question_hold(cur, item)
        self.assertEqual(hold['question_id'], self.qid)
