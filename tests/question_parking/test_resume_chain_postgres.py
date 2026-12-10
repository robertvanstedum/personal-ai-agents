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
                  'core/mc_delegation_dispatcher/sql/007_owner_question_rounds.sql',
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
        scope.activate(self.connect);self.request(doc=getattr(self, 'card_doc', None))
        self.assertEqual(self.send(), 'acknowledged')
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
        from tests.agent_executor_operator.test_operator import Operator, Store, Engine, Clock, Profile, contracts, qualified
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
        self.physical = (op, c, clock, profile, observer)
        self.open()
        park = self.question()['park_operation_id']
        self.assertEqual(self.store.begin_question_park(park)['state'], 'parking')
        op.terminate(intent, 'authority')
        self.store.park_question(park, observer.read(intent))
        return rid

    def park_again(self, rid, *, begin=True):
        """The same item, running its resumed generation, asks the owner a further question."""
        op, c, clock, profile, observer = self.physical
        row = self.item(rid)
        intent = c.LaunchIntent(str(uuid4()), str(row['request_id']), row['generation'], 'principal', 'dev',
                                profile.profile_id, profile.digest, profile.repository_id, profile.commit, 'Synthetic brief',
                                (clock.now() + timedelta(seconds=20)).isoformat(), 10000, 1024)
        permit = c.Permit(intent.request_id, intent.generation, (clock.now() + timedelta(seconds=8)).isoformat(),
                          clock.now().isoformat())
        op.launch(intent, permit)
        self.qid = 'Q-' + str(uuid4())
        self.open()
        park = self.question()['park_operation_id']
        if begin:
            self.assertEqual(self.store.begin_question_park(park)['state'], 'parking')
        op.terminate(intent, 'authority')
        receipt = self.store.park_question(park, observer.read(intent))
        self.assertEqual(receipt['kind'], 'question_park')
        return park

    def round_resumed(self, text):
        """Owner answers the current question; prepare, ACK and activation follow. -> resume operation."""
        self.answer(text)
        r = self.post('resume', self.body('resume'));self.assertEqual(r.status_code, 200, r.json)
        op = r.json['operation_id']
        self.store.prepare_question_resume(op)
        ack = self.questions.complete_bridge(self.qid, op);self.assertEqual(ack['outcome'], 'accepted', ack)
        self.store.activate_question_resume(op)
        return op

    def consumed(self, op):
        claim = self.fresh_claim();self.assertEqual(claim['state'], 'claimed', claim)
        result = self.questions.complete_consumption(self.qid, op)
        self.assertEqual(result['outcome'], 'accepted', result)
        return claim

    def door(self):
        from services.partnership_tasks.runner_door import RunnerDoor
        svc = self.svc
        class Seat:
            def __init__(self, token):self.token = token
            def submit(self, command):return svc.submit(command, self.token)
            def get(self, kind, ident):return svc.get(kind, ident, self.token)
        return RunnerDoor(self.connect, principal='principal', environment='dev', reader=Seat('tok-principal'),
                          seats={self.task()['holder']: Seat('tok-mc')}, task_environment=svc.environment)

    def effective_fence(self, rid):
        from core.mc_delegation_dispatcher.question_parking import effective_card_fence
        row = self.item(rid)
        admitted = self.sql("""SELECT fence FROM guild.mc_task_operations WHERE card_id=%s AND kind='admit_bundle'
            AND applied""", (row['card_id'],))[0]['fence']
        with self.store._tx() as cur:
            return effective_card_fence(cur, 'principal', 'dev', row['card_id'], admitted)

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

    # -- consumption and further rounds (finding 4) ---------------------------

    def test_consumption_after_handover_clears_barrier_and_runner_door_picks_up(self):
        rid, op, activation = self.activated()
        ack = self.question()['resume_ack']
        self.assertEqual(self.store.question_resumes_to_consume(), [])          # not handed out yet
        before_task, before_q = self.task(), self.question()
        refused = self.questions.complete_consumption(self.qid, op)
        self.assertEqual((refused['outcome'], refused.get('code')), ('refused', 'question_continuation_not_claimed'))
        self.assertEqual((self.task(), self.question()), (before_task, before_q))
        claim = self.fresh_claim();self.assertEqual(claim['state'], 'claimed', claim)
        self.assertEqual(self.store.question_resumes_to_consume(),
                         [dict(question_id=self.qid, operation_id=op, request_id=rid)])
        # Before consumption the card is still at its admission fence: the door leaves the task alone.
        self.assertEqual(self.door().pass_once(), [])
        self.assertEqual(self.task()['state'], 'submitted')
        result = self.questions.complete_consumption(self.qid, op)
        self.assertEqual(result['outcome'], 'accepted', result)
        task, q, item = self.task(), self.question(), self.item(rid)
        self.assertNotIn('pending_question_resume', task)
        self.assertEqual((task['state'], task['fence_generation']), ('submitted', ack['target_fence']))
        self.assertEqual(q['state'], 'closed')
        proof = q['resume_consumed']
        consume = self.sql("SELECT * FROM guild.mc_task_operations WHERE kind='question_resume_consume'")
        self.assertEqual(len(consume), 1)
        self.assertEqual((proof['consume_receipt_digest'], proof['activation_digest'], proof['generation']),
                         (consume[0]['digest'], activation['digest'], item['generation']))
        self.assertEqual(consume[0]['fence'], task['fence_generation'])
        self.assertEqual(item['facts']['owner_question']['phase'], 'consumed')
        self.assertEqual(item['facts']['owner_question']['consume_digest'], consume[0]['digest'])
        self.assertEqual(len(self.events('item.question_consumed', rid)), 1)
        self.assertEqual(self.effective_fence(rid), task['fence_generation'])
        again = self.questions.complete_consumption(self.qid, op)
        self.assertEqual(again['outcome'], 'accepted');self.assertTrue(again.get('replayed'))
        self.assertEqual(self.store.question_resumes_to_consume(), [])
        # The runner door now moves the task to working; the running item renews and reports under ordinary rules.
        sent = self.door().pass_once()
        self.assertIn(('task.transition:working', self.tid, 'accepted'), sent)
        self.assertEqual(self.task()['state'], 'working')
        self.assertTrue(self.store.renew(rid, claim['envelope']['generation'], protocol=2, runner_id=RUNNER))
        out = self.result(claim['envelope'], runner=RUNNER, unit='minutes', amount=0.01)
        self.assertNotEqual(out.get('state'), 'refused', out)
        self.assertEqual(self.item(rid)['state'], 'completed')

    def test_consumption_replay_completes_the_dispatcher_half_after_a_crash(self):
        rid, op, activation = self.activated()
        self.fresh_claim()
        # Crash between Journal's durable write and the PG commit: the PG half rolls back.
        def crash_after_journal(*args):
            from services.partnership_tasks.journal import Journal
            real = Journal._apply
            def apply_then_fail(journal, *a, **k):
                out = real(journal, *a, **k)
                raise RuntimeError('synthetic crash after durable intent')
            return patch.object(Journal, '_apply', apply_then_fail)
        with crash_after_journal(), self.assertRaisesRegex(RuntimeError, 'synthetic crash'):
            self.questions.complete_consumption(self.qid, op)
        self.assertIn('resume_consumed', self.question())
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_ready')
        self.assertEqual(self.sql("SELECT * FROM guild.mc_task_operations WHERE kind='question_resume_consume'"), [])
        replay = self.questions.complete_consumption(self.qid, op)
        self.assertEqual(replay['outcome'], 'accepted', replay);self.assertTrue(replay.get('replayed'))
        consume = self.sql("SELECT * FROM guild.mc_task_operations WHERE kind='question_resume_consume' AND applied")
        self.assertEqual(consume[0]['digest'], self.question()['resume_consumed']['consume_receipt_digest'])
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'consumed')

    def test_an_activated_resume_is_never_taken_back(self):
        rid, op, activation = self.activated()
        for phase in ('parking', 'parked', 'resume_pending'):
            with self.assertRaisesRegex(Exception, 'question_hold_downgrade'):
                self.sql("UPDATE guild.mc_delegations SET state='paused',lease_until=NULL,"
                         "facts=jsonb_set(facts,'{owner_question,phase}',to_jsonb(%s::text)) WHERE request_id=%s", (phase, rid))
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_ready')

    def test_conflicting_answer_after_handover_blocks_consumption(self):
        rid, op, activation = self.activated()
        self.fresh_claim()
        r = self.post('answer', self.body(text='A different owner choice'))
        self.assertEqual(r.json['disposition'], 'conflicting', r.json)
        refused = self.questions.complete_consumption(self.qid, op)
        self.assertEqual(refused['outcome'], 'refused', refused)
        self.assertIn('pending_question_resume', self.task())
        self.assertEqual(self.item(rid)['facts']['owner_question']['phase'], 'resume_ready')

    def test_second_question_round_on_the_same_item_runs_to_completion(self):
        rid, op1, activation1 = self.activated()
        first_qid = self.qid
        self.consumed(op1)
        self.assertEqual(self.door().pass_once()[0][2], 'accepted')            # working
        round1 = self.item(rid)['facts']['owner_question']
        generation1 = self.item(rid)['generation']
        park2 = self.park_again(rid)
        held = self.item(rid)
        self.assertEqual(held['facts']['owner_question']['question_id'], self.qid)
        self.assertEqual(held['facts']['owner_question']['phase'], 'parked')
        self.assertEqual(held['facts']['owner_question']['source_task_fence'], self.question()['issued_anchor']['fence'])
        self.assertEqual(held['facts']['owner_question_rounds'], [round1])
        self.assertEqual((held['state'], held['lease_until'], held['generation']), ('paused', None, generation1))
        self.assertEqual(self.task()['active_question_ref'], self.qid)
        # The original card is shielded while the owner decides: not listed as stale.
        self.assertEqual(self.store.stale_task_cards(), [])
        op2 = self.round_resumed('Owner chooses B the second time')
        self.assertEqual(self.item(rid)['generation'], generation1 + 1)
        claim = self.consumed(op2)
        self.assertEqual(claim['continuation']['input']['content']['text'], 'Owner chooses B the second time')
        self.assertEqual(claim['continuation']['input']['question_id'], self.qid)
        task = self.task()
        self.assertNotIn('pending_question_resume', task)
        self.assertEqual(self.effective_fence(rid), task['fence_generation'])
        self.assertEqual(self.store.stale_task_cards(), [])
        self.assertEqual(self.svc.get('question', first_qid, 'tok-principal')['state'], 'closed')
        self.assertEqual(len(self.sql("SELECT 1 FROM guild.mc_task_operations WHERE kind='question_resume_consume'")), 2)
        out = self.result(claim['envelope'], runner=RUNNER, unit='minutes', amount=0.01)
        self.assertNotEqual(out.get('state'), 'refused', out)
        self.assertEqual(self.item(rid)['state'], 'completed')
        # Each ACK resubmits the task; the door moves it back to working for the resumed generation.
        self.assertEqual(self.task()['state'], 'submitted')
        self.assertIn(('task.transition:working', self.tid, 'accepted'), self.door().pass_once())
        self.assertEqual(self.task()['state'], 'working')

    def test_round_history_is_append_only(self):
        rid, op1, activation1 = self.activated()
        self.consumed(op1)
        round1 = self.item(rid)['facts']['owner_question']
        self.park_again(rid, begin=False)              # a park without a separate begin archives the round too
        held = self.item(rid)['facts']
        self.assertEqual((held['owner_question']['phase'], held['owner_question_rounds']), ('parked', [round1]))
        with self.assertRaisesRegex(Exception, 'question_rounds_immutable'):
            self.sql("""UPDATE guild.mc_delegations SET facts=jsonb_set(facts,'{owner_question_rounds}','[]'::jsonb)
                WHERE request_id=%s""", (rid,))
        with self.assertRaisesRegex(Exception, 'question_hold_downgrade|question_round_archive_invalid'):
            self.sql("""UPDATE guild.mc_delegations SET facts=jsonb_set(facts,'{owner_question,question_id}','"Q-other"')
                WHERE request_id=%s""", (rid,))

    def test_unconsumed_round_cannot_be_replaced_by_a_new_question(self):
        rid, op1, activation1 = self.activated()
        self.fresh_claim()                                                      # handed out, not yet consumed
        with self.assertRaisesRegex(Exception, 'question_hold_downgrade'):
            self.sql("""UPDATE guild.mc_delegations SET facts=facts||jsonb_build_object('owner_question',
                jsonb_set(facts->'owner_question','{question_id}','"Q-other"')) WHERE request_id=%s""", (rid,))
        # And the canonical side still holds the barrier: no second question opens.
        self.qid = 'Q-' + str(uuid4())
        t = self.task()
        body = dict(request_id=str(uuid4()), question_id=self.qid, task_id=self.tid, data_scope='personal',
                    task_revision=t['revision'], task_fence=t['fence_generation'], text='Again?', choices=['A', 'B'])
        answer = self.questions.command('open', 'tok-mc', json.dumps(body).encode())
        self.assertNotEqual(answer.get('answer'), 'recorded', answer)

    def test_next_card_step_is_admitted_and_claimed_after_a_consumed_round(self):
        from test_cards_postgres import card as build_card, art, CAPS, facts
        self.card_doc = build_card('C-chain-steps', fix=0)
        rid, op, activation = self.activated()
        claim = self.consumed(op)
        self.door().pass_once()
        out = self.result(claim['envelope'], runner=RUNNER, unit='minutes', amount=0.01,
                          artifacts=[art('patch', 'chain')])
        self.assertNotEqual(out.get('state'), 'refused', out)
        steps = self.sql("SELECT request_id,step,state FROM guild.mc_delegations WHERE card_id='C-chain-steps' ORDER BY queue_seq")
        self.assertEqual([r['step'] for r in steps], ['build', 'review'], steps)
        self.store.heartbeat(RUNNER, 'online', CAPS, protocol=2, facts=facts(RUNNER))
        review = self.store.claim(RUNNER, CAPS, protocol=2, claim_id=str(uuid4()), held=[])
        self.assertEqual(review['state'], 'claimed', review)
        self.assertEqual(review['step'], 'review')
        self.assertNotIn('continuation', review)
