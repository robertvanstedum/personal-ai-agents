"""Real Journal and disposable PostgreSQL scoped cutover regressions."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
import threading
import unittest
from uuid import uuid4
from tests.partnership.test_root_admission_postgres import DSN,PostgresFixture,AUTH,GRANTS
import tests.partnership.test_root_admission_postgres as root_fixture
from core.mc_delegation_dispatcher.store import DispatcherStore,AuthorityRefused
from core.mc_delegation_dispatcher.scoped_execution import JournalDispatcherScope,WorkerCredential,assignment_ref
from core.minimoi_actions.installation import EpochPin,InstallationAuthority
from core.minimoi_actions.enrollment import EnrollmentStore,Subject
from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
from core.minimoi_actions.context import ActionContractError

@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class ScopedDispatcherTests(PostgresFixture,unittest.TestCase):
    migrations=(*root_fixture.RootAdmissionTests.migrations,'core/minimoi_actions/sql/007_installation_authority.sql','core/minimoi_actions/sql/008_runtime_enrollment.sql','core/minimoi_actions/sql/010_scoped_controls.sql','core/mc_delegation_dispatcher/sql/005_dispatcher_cutover.sql')
    request=root_fixture.RootAdmissionTests.request
    send=root_fixture.RootAdmissionTests.send
    rows=root_fixture.RootAdmissionTests.rows
    def setUp(self):
        # Privileged disposable fixture reset, never a product reset API.
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute('DROP TABLE guild.mc_dispatcher_cutovers')
            cur.execute(Path(self.migrations[-1]).read_text())
        root_fixture.RootAdmissionTests.setUp(self)
        self.legacy=self.store
        self.pin=EpochPin('fixture-'+str(uuid4()),'dev',str(uuid4()))
        with self.connect() as conn:
            InstallationAuthority().initialize(conn,self.pin);InstallationAuthority().activate(conn,self.pin)
        task=self.svc.get('task',self.tid,'tok-principal');self.seat=task['holder']
        subject=Subject('principal',self.tid,'executor','host-a','worker-a',self.seat,'session-a','run-a','dispatch-a',1,'synthetic-qualified',assignment_ref(task,'holder',self.seat),'policy','fakework','synthetic')
        with self.connect() as conn:self.issued=EnrollmentStore().issue(conn,self.pin,subject,expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))
        self.worker=WorkerCredential(self.issued.token,'mac-a',self.seat,'holder','host-a','worker-a','policy')
        self.scope=JournalDispatcherScope(self.svc,pin=self.pin,principal='principal',data_scope=task['data_scope'],worker_resolver=lambda conn,task,runner:self.worker)
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=self.scope,principal='principal',environment='dev',authority=AUTH,grants=GRANTS)
        self.port.store=self.store
        def admit(op,dg,*,task_id,fence_generation,attempt):
            return self.scope.through_root_admission(self.port.root_admission,self.store,op,dg,task_id,fence_generation,attempt,lambda ob,proof:self.port._admit(op,dg,task_id,fence_generation,attempt,ob,proof))
        self.port.admit=admit
    def tearDown(self):
        # Remove only this class's immutable marker in the disposable fixture.
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute('DROP TABLE guild.mc_dispatcher_cutovers')
            cur.execute(Path(self.migrations[-1]).read_text())
    def admit(self):
        self.scope.activate(self.connect);self.request();self.assertEqual(self.send(),'acknowledged')
    def check(self,runner='mac-a'):
        with self.store._tx() as cur:self.store._execution(cur,{'card_id':'C-root-1'},runner)
    def stop(self,kind='task',target=None):
        with self.scope.guard(),self.connect() as conn:
            return ScopedControls().command(conn,self.pin,'principal',Command(str(uuid4()),Target(kind,target or self.tid),'stop',0,'owner','revision-1'))
    def test_actual_approval_and_enrollment(self):
        self.admit();self.check();self.assertEqual(len(self.rows()),1)
    def test_cutover_explicit_legacy_observation_survives(self):
        with self.legacy._tx():pass
        self.scope.activate(self.connect)
        with self.assertRaisesRegex(AuthorityRefused,'enrollment_required'):
            with self.legacy._tx():pass
        self.assertIsNone(self.legacy.by_job('absent'))
    def test_cutover_waits_for_old_transaction(self):
        entered,release=threading.Event(),threading.Event()
        def old():
            with self.legacy._tx():entered.set();self.assertTrue(release.wait(2))
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(old);self.assertTrue(entered.wait(2));second=pool.submit(self.scope.activate,self.connect)
            try:self.assertFalse(second.done())
            finally:release.set()
            first.result(3);self.assertEqual(second.result(3),'activated')
    def test_stop_serializes_with_execution(self):
        self.admit();entered,release=threading.Event(),threading.Event()
        def execution():
            with self.store._tx() as cur:
                self.store._execution(cur,{'card_id':'C-root-1'},'mac-a');entered.set();self.assertTrue(release.wait(2))
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(execution);self.assertTrue(entered.wait(2));second=pool.submit(self.stop)
            try:self.assertFalse(second.done())
            finally:release.set()
            first.result(3);second.result(3)
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'scoped_control'):self.check()
    def test_seat_stop(self):
        self.admit();self.stop('seat',self.seat)
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'scoped_control'):self.check()
    def test_wrong_requested_worker(self):
        self.admit()
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'worker_unresolved'):self.check('impostor')
    def test_unmapped_and_unactivated(self):
        with self.assertRaisesRegex(AuthorityRefused,'cutover_required'):
            with self.store._tx() as cur:self.store._execution(cur,{})
        self.scope.activate(self.connect)
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'task_unmapped'):
            with self.store._tx() as cur:self.store._execution(cur,{})
    def test_stale_epoch(self):
        self.admit()
        with self.connect() as conn:InstallationAuthority().rotate(conn,self.pin,EpochPin(self.pin.installation,'dev',str(uuid4())))
        with self.assertRaisesRegex(ActionContractError,'epoch_stale'):self.check()
    def test_repeatable_read_refused(self):
        conn=self.connect()
        try:
            conn.set_session(isolation_level='REPEATABLE READ')
            with self.assertRaisesRegex(AuthorityRefused,'isolation_required'):
                with self.store._txn(conn):pass
        finally:conn.close()
    def test_marker_immutable(self):
        self.scope.activate(self.connect)
        for sql in ('DELETE FROM guild.mc_dispatcher_cutovers','TRUNCATE guild.mc_dispatcher_cutovers'):
            with self.connect() as conn:
                with self.assertRaisesRegex(Exception,'dispatcher_cutover_immutable'):
                    with conn.cursor() as cur:cur.execute(sql)

    def test_enrollment_expiry_after_downstream_wait_rolls_back(self):
        self.admit()
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '400 milliseconds' WHERE credential_id=%s",(self.issued.credential_id,))
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'enrollment'):
            with self.store._tx() as cur:
                self.store._execution(cur,{'card_id':'C-root-1'},'mac-a')
                cur.execute('SELECT pg_sleep(0.5)')
                cur.execute("UPDATE guild.mc_delegations SET brief='must rollback'")
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM guild.mc_delegations WHERE brief='must rollback'")
            self.assertEqual(cur.fetchone()[0],0)

    def sql(self,query,args=()):
        from psycopg2.extras import RealDictCursor
        with self.connect() as conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query,args)
            return cur.fetchall() if cur.description else None
    def db_now(self):return self.sql('SELECT clock_timestamp() AS now')[0]['now']
    def claim(self):
        from test_cards_postgres import CAPS,facts
        self.store.heartbeat('mac-a','online',CAPS,protocol=2,facts=facts('mac-a'))
        got=self.store.claim('mac-a',CAPS,protocol=2)
        self.assertIsNotNone(got)
        return got['envelope']
    def outcome(self,env,**kwargs):
        from test_cards_postgres import Cards
        return Cards.result(self,env,**kwargs)
    def test_public_claim_renew_and_stop_reconcile(self):
        self.admit();env=self.claim()
        self.assertTrue(self.store.renew(env['request_id'],env['generation'],protocol=2,runner_id='mac-a'))
        self.stop()
        with self.assertRaises((AuthorityRefused,ActionContractError)):
            self.store.renew(env['request_id'],env['generation'],protocol=2,runner_id='mac-a')
        answer=self.store.reconcile('mac-a',env['request_id'],env['generation'],{'child':'stopped','checkpoint':None},[],protocol=2)
        self.assertEqual(answer['answer'],'stop')
        self.assertEqual(self.sql('SELECT state FROM guild.mc_delegations')[0]['state'],'interrupted')
    def test_revoked_enrollment_refuses_public_claim(self):
        self.admit()
        self.sql('UPDATE guild.mc_runtime_enrollments SET revoked_at=clock_timestamp() WHERE credential_id=%s',(self.issued.credential_id,))
        with self.assertRaises((AuthorityRefused,ActionContractError)):self.claim()
    def multi_card(self):
        from test_cards_postgres import card
        self.scope.activate(self.connect);self.request(doc=card('C-root-1'));self.assertEqual(self.send(),'acknowledged')
        return self.claim()
    def test_next_step_expiry_keeps_original_result(self):
        from unittest.mock import patch
        from test_cards_postgres import art
        env=self.multi_card();original=self.store._write_step
        def delayed(cur,*args,**kwargs):
            out=original(cur,*args,**kwargs)
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(self.issued.credential_id,))
            return out
        with patch.object(self.store,'_write_step',side_effect=delayed):
            self.assertEqual(self.outcome(env,artifacts=[art('output','b'),art('patch','b')])['state'],'accepted')
        rows=self.sql('SELECT state FROM guild.mc_delegations')
        self.assertEqual([r['state'] for r in rows],['completed'])
    def test_rolled_back_next_step_drops_python_checks(self):
        from unittest.mock import patch
        from test_cards_postgres import art
        env=self.multi_card();original=self.store._write_step
        def rejected(cur,*args,**kwargs):
            original(cur,*args,**kwargs)
            raise AuthorityRefused('synthetic_next_refused')
        with patch.object(self.store,'_write_step',side_effect=rejected):
            self.assertEqual(self.outcome(env,artifacts=[art('output','b'),art('patch','b')])['state'],'accepted')
        self.assertEqual([r['state'] for r in self.sql('SELECT state FROM guild.mc_delegations')],['completed'])
    def test_retry_expiry_keeps_failed_outcome(self):
        from unittest.mock import patch
        env=self.multi_card();original=self.store._retry
        def delayed(cur,*args,**kwargs):
            out=original(cur,*args,**kwargs)
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(self.issued.credential_id,))
            return out
        with patch.object(self.store,'_retry',side_effect=delayed):
            self.assertEqual(self.outcome(env,status='failed',detail={'exit_code':1})['state'],'accepted')
        self.assertEqual([r['state'] for r in self.sql('SELECT state FROM guild.mc_delegations')],['failed'])

    def test_stop_allows_actual_outcome_without_new_execution(self):
        env=self.multi_card();self.stop()
        from test_cards_postgres import art
        self.assertEqual(self.outcome(env,artifacts=[art('output','b'),art('patch','b')])['state'],'accepted')
        self.assertEqual([r['state'] for r in self.sql('SELECT state FROM guild.mc_delegations')],['completed'])

    def test_reconcile_stop_survives_expiry_during_release(self):
        from unittest.mock import patch
        self.admit();env=self.claim();original=self.store._release
        def delayed(cur,*args,**kwargs):
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(self.issued.credential_id,))
            return original(cur,*args,**kwargs)
        with patch.object(self.store,'_release',side_effect=delayed):
            out=self.store.reconcile('mac-a',env['request_id'],env['generation'],{'child':'stopped','checkpoint':{'name':'missing','digest':'sha256:'+'a'*64}},[])
        self.assertEqual(out['answer'],'stop')
        self.assertEqual(out['code'],'checkpoint_mismatch')
        self.assertEqual(self.sql('SELECT state FROM guild.mc_delegations')[0]['state'],'interrupted')

    def test_real_downstream_lock_wait_rechecks_expiry(self):
        import time
        self.admit()
        lock=self.connect();entered=threading.Event()
        with lock.cursor() as cur:cur.execute('SELECT pg_advisory_xact_lock(739001)')
        self.sql("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '500 milliseconds' WHERE credential_id=%s",(self.issued.credential_id,))
        def execute():
            with self.store._tx() as cur:
                self.store._execution(cur,{'card_id':'C-root-1'},'mac-a');entered.set()
                cur.execute('SELECT pg_advisory_xact_lock(739001)')
                cur.execute("UPDATE guild.mc_delegations SET brief='must rollback'")
        try:
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(execute);self.assertTrue(entered.wait(2))
                time.sleep(.65);self.assertFalse(future.done());lock.rollback()
                with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'enrollment'):future.result(3)
        finally:lock.close()
        self.assertEqual(self.sql("SELECT count(*) AS n FROM guild.mc_delegations WHERE brief='must rollback'")[0]['n'],0)

    def test_effect_dispatch_stopped_but_readback_allowed_in_quarantine(self):
        import json
        from core.mc_delegation_dispatcher.store import EFFECT_POLICY
        from core.minimoi_actions.grants import GrantDefinition
        from core.minimoi_actions.requests import ToolRequest
        from test_cards_postgres import SINK
        self.admit();env=self.claim();gid=str(uuid4());args={'op':'e1'}
        digest=ToolRequest(SINK,1,json.dumps(args).encode()).arguments_sha256
        definition=GrantDefinition(gid,'principal','dev','C-root-1',('owner-turn',),('fakework',),EFFECT_POLICY,SINK,1,(digest,),1,self.db_now()+timedelta(minutes=5),work_id='C-root-1')
        with self.scope.guard(),self.connect() as conn:InstallationAuthority().issue_grant(conn,self.pin,GRANTS,definition)
        e={'op':'prepare','key':'e1','grant_id':gid,'request':{'operation':SINK,'operation_version':1,'arguments':args}}
        def call(doc,store=None):return (store or self.store).effect('mac-a',env['request_id'],env['generation'],doc)
        self.assertEqual(call(e)['state'],'ok')
        lease=call({**e,'op':'claim'})['lease'];lease={k:lease[k] for k in ('receipt_generation','token','mode')}
        self.assertEqual(call({**e,'op':'dispatch','lease':lease})['state'],'ok')
        self.stop()
        with self.assertRaises((AuthorityRefused,ActionContractError)):call({**e,'op':'dispatch','lease':lease})
        self.sql('UPDATE guild.mc_installations SET active=false WHERE installation=%s',(self.pin.installation,))
        self.assertEqual(call({**e,'op':'finish','lease':lease,'state':'unknown','evidence':None})['state'],'ok')
        self.assertEqual(call({**e,'op':'reconcile'},self.legacy)['code'],'dispatcher_enrollment_required')
        self.assertEqual(call({**e,'op':'reconcile'})['state'],'ok')

    def test_changed_actual_holder_invalidates_existing_enrollment(self):
        from tests.partnership.synth import cmd
        self.admit();task=self.svc.get('task',self.tid,'tok-principal')
        result=self.svc.submit(cmd('task.assign','task',self.tid,{'role':'holder','seat':'cos','reason':'handover'},expected=task['revision']),'tok-mc')
        self.assertEqual(result['outcome'],'accepted')
        with self.assertRaises((AuthorityRefused,ActionContractError)):self.check()

    def test_actual_lead_stop_is_distinct_from_worker_holder(self):
        from tests.partnership.synth import cmd
        task=self.svc.get('task',self.tid,'tok-principal')
        result=self.svc.submit(cmd('task.assign','task',self.tid,{'role':'lead','seat':'cos','reason':'handover'},expected=task['revision']),'tok-principal')
        self.assertEqual(result['outcome'],'accepted')
        from tests.partnership.test_harness_port_postgres import card
        from core.mc_delegation_dispatcher.cards import Catalogue
        from tests.partnership.synth import approve_admission
        self.scope.activate(self.connect)
        task=self.svc.get('task',self.tid,'tok-principal');doc=card('C-root-1')
        dg='sha256:'+Catalogue.load().compile(doc).digest
        result=self.svc.submit(cmd('task.request_admission','task',self.tid,dict(operation_id='OB-root-1',bundle_digest=dg,
            bundle_ref=dict(store='harness',id=doc['card_id'],edition=None,digest=dg),fence_generation=task['fence_generation'],card=doc),expected=task['revision']),'tok-cos')
        self.assertEqual(result['outcome'],'accepted')
        self.assertEqual(approve_admission(self.svc,'OB-root-1')['outcome'],'accepted')
        self.assertEqual(self.send(),'acknowledged');self.check()
        self.stop('seat','cos')
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'scoped_control'):self.check()

    def test_lost_ack_claim_replay_cannot_bypass_stop(self):
        from test_cards_postgres import CAPS,facts
        self.admit();cid=str(uuid4())
        self.store.heartbeat('mac-a','online',CAPS,protocol=2,facts=facts('mac-a'))
        first=self.store.claim('mac-a',CAPS,protocol=2,claim_id=cid,held=[])
        second=self.store.claim('mac-a',CAPS,protocol=2,claim_id=cid,held=[])
        self.assertEqual(first['envelope']['request_id'],second['envelope']['request_id'])
        self.assertTrue(second['replayed']);self.stop()
        with self.assertRaises((AuthorityRefused,ActionContractError)):
            self.store.claim('mac-a',CAPS,protocol=2,claim_id=cid,held=[])
        self.assertEqual(self.sql('SELECT generation FROM guild.mc_delegations')[0]['generation'],1)

    def test_own_approval_grant_is_epoch_bound(self):
        self.admit()
        with self.store._tx() as cur:
            cur.execute('SELECT * FROM guild.mc_delegations');row=cur.fetchone()
            gid=self.store._admission_grant(cur,row,str(uuid4()),'owner-turn-new')
            InstallationAuthority().check_grant(cur.connection,self.pin,gid,'principal')

    def journal_fixture_update(self,task_id,**changes):
        # Synthetic retained-state fixture only, through real Journal locking.
        # Exercise combinations of status and hold independently (restored rows
        # may retain the hold even while reporting working/submitted status).
        from services.partnership_tasks.journal import Plan,Write
        from core.canonical_json import digest
        row=self.svc.get('task',task_id,'tok-principal')
        row={**row,**changes,'revision':row['revision']+1}
        self.svc.journal.run('fixture-'+str(uuid4()),digest(row),lambda:Plan([Write('tasks/'+task_id+'.json',row)],row['revision'],'synthetic.retained-state'))

    def test_lead_unavailable_task_hold_independent_of_status(self):
        self.admit();env=self.claim()
        for state in ('working','submitted'):
            with self.subTest(state=state):
                self.journal_fixture_update(self.tid,state=state,waiting={'reason':'lead_unavailable','who_can_unblock':'principal'})
                with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'dispatcher_lead_unavailable'):
                    self.store.renew(env['request_id'],env['generation'],protocol=2,runner_id='mac-a')
        # The hold forbids new execution, never the original observed result.
        self.assertEqual(self.outcome(env)['state'],'accepted')
        self.assertEqual(self.sql('SELECT state FROM guild.mc_delegations')[0]['state'],'completed')

    def test_lead_unavailable_ancestor_hold_and_observation(self):
        self.admit();env=self.claim();parent=self.flow.promoted_task('0002')
        self.journal_fixture_update(self.tid,parent_ref=parent)
        self.check()  # Same actual Journal topology without the hold is valid.
        for state in ('working','submitted'):
            with self.subTest(state=state):
                self.journal_fixture_update(parent,state=state,waiting={'reason':'lead_unavailable','who_can_unblock':'principal'})
                with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'dispatcher_lead_unavailable'):self.check()
        self.assertIsNotNone(self.store.by_job('C-root-1.build'))
        self.assertEqual(self.outcome(env)['state'],'accepted')

    def test_real_lead_unavailable_command_keeps_result_path(self):
        from tests.partnership.test_parent_child import block_lead
        self.admit();env=self.claim()
        self.assertEqual(block_lead(self.svc,self.tid)['outcome'],'accepted')
        with self.assertRaisesRegex((AuthorityRefused,ActionContractError),'dispatcher_lead_unavailable'):self.check()
        self.assertEqual(self.outcome(env)['state'],'accepted')
