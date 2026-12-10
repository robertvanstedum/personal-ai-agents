"""Real canonical question commands/Journal and PG; no live executor qualification."""
from pathlib import Path
import json
import unittest
import psycopg2
from core.mc_delegation_dispatcher.question_parking import CanonicalQuestions,operation_id
from core.mc_delegation_dispatcher.scoped_execution import JournalDispatcherScope
from tests.partnership import test_owner_questions_postgres as fixture


class CanonicalParkingTests(fixture.OwnerQuestionTests):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with cls.connect() as conn,conn.cursor() as cur:
            cur.execute((Path(__file__).parents[2]/'core/mc_delegation_dispatcher/sql/006_owner_question_hold.sql').read_text())

    def scope(self):
        return JournalDispatcherScope(self.svc,pin=self.pin,principal='principal',data_scope='personal',
                                      worker_resolver=lambda *_:None)

    def test_exact_open_binding_and_answer_does_not_change_park_identity(self):
        self.open();scope=self.scope();q=self.question()
        with scope.guard():first=CanonicalQuestions(scope).load(q['park_operation_id'])
        self.answer()
        with scope.guard():second=CanonicalQuestions(scope).load(q['park_operation_id'])
        self.assertEqual(first.source_digest,second.source_digest)
        self.assertEqual(first.operation_id,second.operation_id)
        self.assertEqual(first.task,second.task)

    def test_resume_requires_ack_and_exact_selected_bytes(self):
        self.open();self.answer();reply=self.post('resume',self.body('resume'))
        op=reply.json['operation_id'];scope=self.scope()
        with scope.guard():
            binding=CanonicalQuestions(scope).load(op)
            self.assertEqual(binding.continuation['content']['text'],'Owner chooses A')
            task,ancestors=scope.question_task(binding)
            self.assertEqual(task['state'],'waiting')
            with self.assertRaisesRegex(ValueError,'ack_missing'):CanonicalQuestions(scope).load(op,acknowledged=True)
            with self.assertRaisesRegex(ValueError,'not_executable'):scope.task(self.tid)
        self.assertEqual(operation_id(op,'prepare'),operation_id(op,'prepare'))
        self.assertNotEqual(operation_id(op,'prepare'),operation_id(op,'activate'))

    def test_durable_operation_context_immutable_after_commit(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("""INSERT INTO guild.mc_task_operations(principal,environment,operation_id,kind,task_id,digest,fence,applied,context)
                VALUES('principal','dev','Q-immutable','question_resume_prepare','T','sha256:synthetic',1,true,'{}')""")
        with self.connect() as conn:
            with self.assertRaisesRegex(psycopg2.Error,'question_operation_immutable'):
                with conn.cursor() as cur:cur.execute("UPDATE guild.mc_task_operations SET context='{}'::jsonb||'{\"changed\":true}'::jsonb WHERE operation_id='Q-immutable'")

    def admitted_item(self):
        import tests.partnership.test_root_admission_postgres as root
        from test_cards_postgres import CAPS,facts
        root.RootAdmissionTests.request(self)
        self.assertEqual(root.RootAdmissionTests.send(self),'acknowledged')
        self.store.heartbeat('mac-a','online',CAPS,protocol=2,facts=facts('mac-a'))
        claim=self.store.claim('mac-a',CAPS,protocol=2,claim_id='11111111-1111-4111-8111-111111111111',held=[])
        self.assertEqual(claim['state'],'claimed',claim)
        rid=claim['envelope']['request_id']
        with self.store._tx() as cur:return self.store._item(cur,rid)

    def held_item(self):
        row=self.admitted_item()
        q=dict(schema='dispatcher.owner_question/1',phase='parked',question_id=self.qid,task_id=self.tid,
            park_operation_id='OB-qpark-'+'a'*40,source_task_fence=0,waiting_task_fence=1,
            item_generation=row['generation'],observation_ref='sha256:'+'b'*64,blockers=[])
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_delegations SET state='paused',lease_until=NULL,facts=facts||jsonb_build_object('owner_question',%s::jsonb) WHERE request_id=%s",(json.dumps(q),row['request_id']))
        with self.store._tx() as cur:return self.store._item(cur,row['request_id'])

    def test_held_claim_replay_and_generic_resume_never_lease(self):
        from core.mc_delegation_dispatcher.store import AuthorityRefused
        row=self.held_item()
        with self.store._tx() as cur:
            replay=self.store._claim_replay(cur,'mac-a','11111111-1111-4111-8111-111111111111')
            self.assertEqual(replay['state'],'claim_superseded')
            result=self.store._reconcile(cur,row,'mac-a',row['generation'],{'child':'stopped'},[])
            self.assertEqual(result['answer'],'owner_question');self.assertIsNone(result['lease_until'])
            self.assertEqual(self.store._unreconciled(cur,'mac-a'),[])
            self.assertIsNone(self.store._owed(cur,'mac-a','mac-a',[]))
            with self.assertRaisesRegex(AuthorityRefused,'handshake'):self.store._resume(cur,row,'mac-a')

    def test_database_rejects_hold_downgrade_and_early_lease(self):
        row=self.held_item()
        for clause in ("facts=facts-'owner_question'", "state='claimed',lease_until=clock_timestamp()+interval '10 seconds'",
                       "generation=generation+1", "facts=jsonb_set(facts,'{owner_question,phase}','\"closed\"')"):
            with self.connect() as conn:
                with self.assertRaisesRegex(psycopg2.Error,'question_'):
                    with conn.cursor() as cur:cur.execute('UPDATE guild.mc_delegations SET '+clause+' WHERE request_id=%s',(row['request_id'],))

    def test_stop_of_parked_item_is_not_not_running(self):
        row=self.held_item()
        self.assertEqual(self.store.stop(row['job_id']),'requested')
        with self.store._tx() as cur:self.assertTrue(self.store._item(cur,row['request_id'])['cancel_requested'])

    def park_actual(self,before_containment=None,minutes_known=True):
        from dataclasses import replace
        from datetime import timedelta
        from uuid import uuid4
        from tests.agent_executor_operator.test_operator import Operator,Store,Engine,Clock,Profile,contracts,qualified
        from services.agent_executor_operator.question_parking import ParkingObserver
        from core.mc_delegation_dispatcher.store import DispatcherStore
        row=self.admitted_item()
        # Synthetic minute route only; no paid provider or qualification is installed.
        routes=dict(self.store.authority.routes);routes['fakework']=replace(routes['fakework'],unit='minutes')
        auth=replace(self.store.authority,routes=routes)
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_delegation_reservations SET unit='minutes'")
            cur.execute("UPDATE guild.mc_delegations SET reservation=jsonb_set(reservation,'{unit}','\"minutes\"'),checkpoint=%s::jsonb WHERE request_id=%s",
                        (json.dumps(dict(name='safe-checkpoint',digest='sha256:'+'d'*64)),row['request_id']))
        scope=self.scope()
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=scope,principal='principal',environment='dev',authority=auth,grants=self.store._grants)
        profile=Profile('principal','synthetic-repo','a'*40,'sha256:'+'1'*64,'sha256:'+'2'*64,'sha256:'+'3'*64,
                        'sha256:'+'4'*64,'sha256:'+'5'*64,'synthetic-checkout','synthetic-worker-auth','synthetic-relay')
        clock=Clock(str(uuid4()));c=contracts()
        op=Operator(contracts=c,store=Store(self.tmp.resolve()/'physical'),engine=Engine(self.tmp/'engine.sqlite'),
                    profiles=(profile,),qualification=qualified,clock=clock,operator_id='synthetic-operator')
        # This seam does not claim watchdog/process/Linux qualification; operator
        # phase and original-ID terminal proof are real, Engine alone is synthetic.
        op._watchdog_ready=lambda:None
        intent=c.LaunchIntent(str(uuid4()),str(row['request_id']),row['generation'],'principal','dev',profile.profile_id,profile.digest,
            profile.repository_id,profile.commit,'Synthetic brief',(clock.now()+timedelta(seconds=20)).isoformat(),10000,1024)
        permit=c.Permit(intent.request_id,intent.generation,(clock.now()+timedelta(seconds=8)).isoformat(),clock.now().isoformat())
        op.launch(intent,permit)
        observer=ParkingObserver(op);self.store.configure_question_parking(observer)
        self.open();operation=self.question()['park_operation_id']
        self.assertEqual(self.store.begin_question_park(operation)['state'],'parking')
        if before_containment is not None:before_containment(row)
        op.terminate(intent,'authority')
        if not minutes_known:clock.offset-=3600      # the host clock no longer vouches for the recorded end
        proof=observer.read(intent);self.assertEqual(proof.minutes is not None,minutes_known)
        receipt=self.store.park_question(operation,proof)
        return row,receipt,proof

    def test_actual_park_exactly_once_preserves_reservation_and_deadline(self):
        from decimal import Decimal
        row,receipt,proof=self.park_actual()
        second=self.store.park_question(receipt['operation_id'],proof)
        self.assertEqual(receipt,second)
        with self.store._tx() as cur:
            parked=self.store._item(cur,row['request_id'])
            self.assertEqual(parked['state'],'paused');self.assertIsNone(parked['lease_until'])
            self.assertEqual(parked['deadline'],row['deadline']);self.assertEqual(parked['generation'],row['generation'])
            self.assertGreaterEqual(Decimal(str(parked['reservation']['spent'])),Decimal(proof.minutes))
            self.assertLess(Decimal(str(parked['reservation']['spent']))-Decimal(proof.minutes),Decimal('0.0001'))
            self.assertAlmostEqual(parked['reservation']['reserved']+parked['reservation']['spent'],float(row['reservation']['reserved']))
            self.assertEqual(self.store._unreconciled(cur,'mac-a'),[])
            self.assertIsNone(self.store._owed(cur,'mac-a','mac-a',[]))
        self.assertEqual(self.store.read_question_operation(receipt['operation_id']),receipt)

    def test_actual_park_stop_settles_known_remainder_once_and_sweep_ends(self):
        row,_,_=self.park_actual();self.store.stop(row['job_id'])
        with self.store._tx() as cur:
            current=self.store._item(cur,row['request_id']);self.store._sweep_row(cur,current)
            ended=self.store._item(cur,row['request_id'])
            self.assertEqual(ended['state'],'cancelled');self.assertEqual(ended['reservation']['state'],'settled')
            self.assertEqual(self.store._sweep_row(cur,ended),[])

    def test_park_without_a_clock_witness_holds_the_route_and_can_still_be_stopped(self):
        row,receipt,proof=self.park_actual(minutes_known=False)
        self.assertEqual(self.store.park_question(receipt['operation_id'],proof),receipt)
        where=(row['route'],row['reservation']['day'])
        read='SELECT usage_hold,reserved FROM guild.mc_delegation_reservations WHERE route=%s AND day=%s'
        with self.store._tx() as cur:
            parked=self.store._item(cur,row['request_id']);self.assertEqual(parked['state'],'paused')
            self.assertEqual(parked['facts']['owner_question']['blockers'],['question_usage_unsettled'])
            cur.execute(read,where);kept=cur.fetchone()
            self.assertEqual([i['item_id'] for i in kept['usage_hold']['items']],[str(row['request_id'])])
        self.assertTrue(self.store.resolve_usage_hold(row['route'],note='read from the host log',by='owner'))
        self.store.stop(row['job_id'])
        with self.store._tx() as cur:
            self.store._sweep_row(cur,self.store._item(cur,row['request_id']))
            ended=self.store._item(cur,row['request_id'])
            self.assertEqual((ended['state'],ended['reservation']['state']),('cancelled','usage_unknown'))
            cur.execute(read,where);self.assertEqual(cur.fetchone()['reserved'],kept['reserved'])      # never counted as zero

    def test_resume_without_real_pending_qualification_stays_parked(self):
        row,_,_=self.park_actual();self.answer();r=self.post('resume',self.body('resume'))
        with self.assertRaisesRegex(ValueError,'continuation_unqualified|pending_authority_unavailable|grant_epoch_stale_or_unbound'):
            self.store.prepare_question_resume(r.json['operation_id'])
        with self.store._tx() as cur:
            item=self.store._item(cur,row['request_id'])
            self.assertEqual(item['facts']['owner_question']['phase'],'parked');self.assertIsNone(item['lease_until'])

    def test_concurrent_park_replays_one_usage_event(self):
        from concurrent.futures import ThreadPoolExecutor
        row,receipt,proof=self.park_actual()
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(lambda _:self.store.park_question(receipt['operation_id'],proof),range(2)))
        self.assertEqual(results,[receipt,receipt])
        with self.store._tx() as cur:
            cur.execute("SELECT count(*) AS n FROM guild.mc_delegation_events WHERE kind='item.question_parked' AND item_id=%s",(row['request_id'],))
            self.assertEqual(cur.fetchone()['n'],1)

    def test_exact_question_fence_suppression_does_not_hide_newer_fence(self):
        row,receipt,_=self.park_actual();q=self.question()
        self.store.set_task_fence('question-fence-1',task_id=self.tid,fence=q['waiting_anchor']['fence'],digest='sha256:'+'e'*64)
        self.assertEqual(self.store.stale_task_cards(),[])
        self.store.set_task_fence('question-fence-2',task_id=self.tid,fence=q['waiting_anchor']['fence']+1,digest='sha256:'+'f'*64)
        stale=self.store.stale_task_cards();self.assertEqual(len(stale),1)
        self.assertEqual(stale[0]['card_id'],row['card_id'])

    def test_midnight_transfer_keeps_lifetime_identity_and_remainder(self):
        from core.mc_delegation_dispatcher.question_parking import reservation_identity
        row,_,_=self.park_actual()
        with self.store._tx() as cur:
            current=self.store._item(cur,row['request_id']);before=reservation_identity(current['reservation'])
            # Only disposable fixture clock setup; production uses DB current day.
            cur.execute("UPDATE guild.mc_delegation_reservations SET day=day-1")
            cur.execute("SELECT ((clock_timestamp() AT TIME ZONE 'America/Chicago')::date-1)::text AS day")
            oldday=cur.fetchone()['day'];res=dict(current['reservation'],day=oldday)
            cur.execute('UPDATE guild.mc_delegations SET reservation=%s::jsonb WHERE request_id=%s',(json.dumps(res),row['request_id']))
            current['reservation']=res
            self.store._questions()._roll_day(cur,current)
            self.assertEqual(reservation_identity(current['reservation']),before)
            self.assertEqual(current['reservation']['origin_day'],oldday)
            self.assertNotEqual(current['reservation']['day'],oldday)
            self.assertEqual(current['deadline'],row['deadline'])
            self.store._questions()._roll_day(cur,current)
            cur.execute("SELECT count(*) AS n FROM guild.mc_delegation_events WHERE kind='reservation.question_day_transfer'")
            self.assertEqual(cur.fetchone()['n'],1)

    def test_parked_deadline_ends_and_does_not_loop(self):
        row,_,_=self.park_actual()
        with self.store._tx() as cur:
            cur.execute("UPDATE guild.mc_delegations SET deadline=clock_timestamp()-interval '1 second' WHERE request_id=%s",(row['request_id'],))
            current=self.store._item(cur,row['request_id'])
            self.assertEqual(self.store._sweep_row(cur,current),['timed_out'])
            self.assertEqual(self.store._item(cur,row['request_id'])['reservation']['state'],'settled')

    def test_stop_during_parking_accepts_terminal_containment_only(self):
        def stop_before_proof(row):
            self.assertEqual(self.store.stop(row['job_id']),'requested')
            with self.store._tx() as cur:
                current=self.store._item(cur,row['request_id'])
                self.assertTrue(self.store._unreconciled(cur,'mac-a'))
                self.assertEqual(self.store._sweep_row(cur,current),['cancelled'])
                self.assertEqual(self.store._item(cur,row['request_id'])['reservation']['state'],'kept')
        row,receipt,_=self.park_actual(stop_before_proof)
        self.assertTrue(receipt['context']['terminal_readback'])
        with self.store._tx() as cur:
            ended=self.store._item(cur,row['request_id'])
            self.assertEqual(ended['state'],'cancelled');self.assertIsNone(ended['lease_until'])
            self.assertEqual(ended['reservation']['state'],'settled')
            self.assertIsNone(self.store._owed(cur,'mac-a','mac-a',[]))

    def test_question_before_bridge_tick_refuses_generic_interrupted_result(self):
        from core.mc_delegation_dispatcher.store import DispatcherStore
        row=self.admitted_item();self.open()
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=self.scope(),principal='principal',environment='dev',
                                           authority=self.store.authority,grants=self.store._grants)
        with self.store._tx() as cur:
            result=self.store._result_in(cur,str(row['request_id']),row['generation'],'mac-a','22222222-2222-4222-8222-222222222222',
                row['now'],'interrupted',[],{},None,row['route'],{'amount':None,'unit':'test_units'})
            self.assertEqual(result['code'],'question_execution_held')
            self.assertIsNone(self.store._item(cur,row['request_id'])['result_event_id'])
            self.assertEqual(self.store._reconcile(cur,row,'mac-a',row['generation'],{'child':'stopped'},[])['answer'],'owner_question')
