"""Two canonical tasks and real executor authorities, no providers."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict,replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4
import unittest
from unittest.mock import patch

import test_executor_admission_postgres as executor_fixture
from postgres_fixture_support import DSN,PostgresFixture
from core.mc_delegation_dispatcher import store as store_module
from core.mc_delegation_dispatcher.store import DispatcherStore,AuthorityRefused
from core.mc_delegation_dispatcher.scoped_execution import assignment_ref
from core.minimoi_actions.context import ActionContext,ActionContractError
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.qualification import QualificationStore
from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
from services.agent_coordinator.executor_admission import ExecutorAdmissions
from services.agent_coordinator.installed_admission import StoredQualifications
from tests.partnership.test_harness_port_postgres import card
from test_cards_postgres import CAPS,facts
import test_cards_postgres as cards_fixture

@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class ScopedCandidateTests(PostgresFixture,unittest.TestCase):
    migrations=executor_fixture.ExecutorAdmissionTests.migrations
    setUp=executor_fixture.ExecutorAdmissionTests.setUp
    tearDown=executor_fixture.ExecutorAdmissionTests.tearDown
    private=executor_fixture.ExecutorAdmissionTests.private
    make=executor_fixture.ExecutorAdmissionTests.make
    sql=executor_fixture.ExecutorAdmissionTests.sql
    request=executor_fixture.ExecutorAdmissionTests.request
    send=executor_fixture.ExecutorAdmissionTests.send
    def pair(self,first_host='host-a',second_host='host-b',first_cards=1):
        self.second=self.flow.promoted_task('0002');task=self.svc.get('task',self.second,'tok-principal');u=uuid4().hex
        who=replace(self.who,task_id=self.second,runtime_id='runtime-'+u,instance_id='instance-'+u,session_key='session-'+u,
            run_id='run-'+u,dispatch_id='dispatch-'+u,qualification_ref='observation-'+u,assignment_ref=assignment_ref(task,'holder',task['holder']))
        context=ActionContext('principal',who.actor_id,'dev','conversation-2','executor-issue',who.dispatch_id,1,self.expires,
            who.policy_version,'role','recorded','zero',work_id='work-2')
        bindings=BindingStore(self.connect);registered=bindings.admit(context,who.runtime_call('dev').identity,who.session_key)
        bindings.bind(registered.context_reference,who.runtime_call('dev'))
        descriptor={k:v for k,v in asdict(who).items() if k not in ('principal','task_id','role','actor_id','assignment_ref','policy_version')}
        descriptor['binding_reference']=registered.context_reference
        path=self.private('descriptor-2.json',descriptor)
        requirement=replace(self.requirement,proposal_id='proposal-2')
        with self.connect() as conn:
            QualificationStore().record(conn,self.pin,who,profile=requirement.profile,runtime_digest=requirement.runtime_digest,
                observer='independent-fixture-observer',evidence_ref='synthetic-'+u,evidence=b'Synthetic fixture only, no provider evidence',
                observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=self.expires)
        first=replace(self.mapping,host_id=first_host)
        second=replace(self.mapping,task_id=self.second,host_id=second_host,proposal_id='proposal-2',conversation='conversation-2',
            work_id='work-2',descriptor_path=path,credential_path=str(self.secure/'credential-2.json'))
        self.executor=ExecutorAdmissions(self.svc,pin=self.pin,principal='principal',data_scope='personal',hosts=self.hosts,
            mappings=(first,second),policy=self.policy,qualified=StoredQualifications((self.requirement,requirement)))
        for task_id in (self.tid,self.second):self.executor.issue_to_file(self.connect,task_id,expires_at=self.expires)
        self.scope=self.executor.scope
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=self.scope,principal='principal',environment='dev',
            authority=executor_fixture.scoped_fixture.AUTH,grants=executor_fixture.scoped_fixture.GRANTS)
        self.port.store=self.store;self.scope.activate(self.connect)
        entries=[('OB-one-1','C-one',self.tid)]
        entries.extend(('OB-extra-'+str(i),'C-extra-'+str(i),self.tid) for i in range(1,first_cards))
        entries.append(('OB-two-1','C-two',self.second))
        for op,cid,tid in entries:
            doc=card(cid);doc['attempts']=2
            self.request(op,doc,tid);self.assertEqual(self.send(op),'acknowledged')
        for host in ('host-a','host-b'):self.store.heartbeat(host+':runner','online',CAPS,protocol=2,facts=facts(host))
    def claim(self,host,**kwargs):return self.store.claim(host+':runner',CAPS,protocol=2,**kwargs)
    def row(self,cid):
        return self.sql('SELECT request_id,state,generation,runner_id,lease_until,reservation,grant_id,result_detail FROM guild.mc_delegations WHERE card_id=%s',(cid,))[0]
    def stop(self,task=None,kind='task'):
        with self.scope.guard(),self.connect() as conn:
            ScopedControls().command(conn,self.pin,'principal',Command(str(uuid4()),Target(kind,task or self.tid),'stop',0,'owner','revision-1'))
    def db_now(self):return self.sql('SELECT clock_timestamp() AS now')[0]['now']
    def test_two_hosts_get_only_their_tasks_without_foreign_mutation(self):
        self.pair();before=self.row('C-one');consumed=self.sql('SELECT grant_id,consumed_operations FROM guild.mc_action_grants ORDER BY grant_id')
        got=self.claim('host-b');self.assertEqual(got['card_id'],'C-two');self.assertEqual(self.row('C-one'),before)
        self.assertEqual(self.sql('SELECT grant_id,consumed_operations FROM guild.mc_action_grants ORDER BY grant_id'),consumed)
        self.assertEqual(self.claim('host-a')['card_id'],'C-one')
        self.assertEqual(float(self.sql('SELECT sum(reserved) AS n FROM guild.mc_delegation_reservations')[0]['n']),.5)
    def test_stopped_first_same_host_does_not_block_second_or_release_first(self):
        self.pair(first_host='host-b');self.stop();before=self.row('C-one')
        self.assertEqual(self.claim('host-b')['card_id'],'C-two');self.assertEqual(self.row('C-one'),before)
        self.assertNotIn('reserved',self.row('C-one')['reservation'])
    def test_held_and_fenced_candidates_are_skipped(self):
        from tests.partnership.test_parent_child import block_lead
        self.pair();self.assertEqual(block_lead(self.svc,self.tid)['outcome'],'accepted');before=self.row('C-one')
        self.assertEqual(self.claim('host-b')['card_id'],'C-two');self.assertEqual(self.row('C-one'),before)
    def test_global_installation_stop_and_unknown_resolver_error_are_not_skipped(self):
        self.pair();before=[self.row(c) for c in ('C-one','C-two')]
        with patch.object(self.scope,'resolve_worker',side_effect=ValueError('unrecognized_resolver_failure')):
            with self.assertRaisesRegex(AuthorityRefused,'unrecognized_resolver_failure'):self.claim('host-b')
        self.stop(self.pin.installation,'installation')
        with self.assertRaisesRegex(AuthorityRefused,'scoped_control_stopped'):self.claim('host-b')
        self.assertEqual([self.row(c) for c in ('C-one','C-two')],before)
    def test_global_policy_and_database_errors_are_not_skipped(self):
        self.pair()
        self.sql("UPDATE guild.mc_tool_policy SET policy_version=%s WHERE environment='dev'",('mc-policy:changed:'+'0'*64,))
        with self.assertRaisesRegex(AuthorityRefused,'policy_changed'):self.claim('host-b')
        def broken(conn,task,runner):
            with conn.cursor() as cur:cur.execute('SELECT 1/0')
        import psycopg2
        with patch.object(self.scope,'resolve_worker',side_effect=broken):
            with self.assertRaises(psycopg2.Error):self.claim('host-b')
    def test_scan_budget_is_bounded_and_skips_leave_no_reservations(self):
        self.pair();before=self.row('C-one')
        with patch.object(store_module,'CLAIM_SCAN',1):self.assertIsNone(self.claim('host-b'))
        self.assertEqual(self.row('C-one'),before)
        self.assertEqual(self.sql('SELECT count(*) AS n FROM guild.mc_delegation_reservations')[0]['n'],0)
        self.assertEqual(self.claim('host-b')['card_id'],'C-two')
    def test_own_replay_and_lease_keep_identity_and_stop_still_refuses(self):
        self.pair();cid=str(uuid4());first=self.claim('host-a',claim_id=cid,held=[])
        again=self.claim('host-a',claim_id=cid,held=[])
        self.assertEqual(first['envelope'],again['envelope']);self.assertTrue(again['replayed'])
        env=first['envelope'];self.assertTrue(self.store.renew(env['request_id'],env['generation'],protocol=2,runner_id='host-a:runner'))
        before=self.row('C-two');self.stop()
        with self.assertRaises(AuthorityRefused):self.claim('host-a',claim_id=cid,held=[])
        self.assertEqual(self.row('C-two'),before)
    def test_concurrent_hosts_share_budget_without_skip_leakage(self):
        from decimal import Decimal
        self.pair();route=replace(self.store.authority.routes['fakework'],per_day=Decimal('.5'))
        self.store.authority=replace(self.store.authority,routes=MappingProxyType({'fakework':route}))
        with ThreadPoolExecutor(2) as pool:answers=list(pool.map(self.claim,('host-a','host-b')))
        self.assertEqual({a['card_id'] for a in answers},{'C-one','C-two'})
        self.assertEqual(float(self.sql('SELECT sum(reserved) AS n FROM guild.mc_delegation_reservations')[0]['n']),.5)
    def test_retry_handover_skip_preserves_existing_reservation_and_generation(self):
        self.pair(second_host='host-a');got=self.claim('host-a');env=got['envelope']
        self.assertEqual(cards_fixture.Cards.result(self,env,status='failed',detail={'exit_code':1},runner='host-a:runner')['code'],'retry')
        self.stop();before=self.row('C-one')
        self.assertEqual(self.claim('host-a')['card_id'],'C-two');self.assertEqual(self.row('C-one'),before)
        self.assertEqual(before['generation'],2)
        self.assertEqual(float(self.sql('SELECT sum(reserved) AS n FROM guild.mc_delegation_reservations')[0]['n']),.375)

    def test_bounded_polls_progress_past_more_than_one_window_of_foreign_tasks(self):
        self.pair(first_cards=17)
        self.assertIsNone(self.claim('host-b'))
        self.assertEqual(self.claim('host-b')['card_id'],'C-two')
        untouched=self.sql("SELECT state,generation,reservation FROM guild.mc_delegations WHERE card_id<>'C-two'")
        self.assertEqual(len(untouched),17)
        self.assertTrue(all(r['state']=='queued' and r['generation']==0 and 'reserved' not in r['reservation'] for r in untouched))

    def test_candidate_rollback_removes_reservation_and_pending_checks(self):
        self.pair(first_host='host-b');before=self.row('C-one');original=self.store._admit
        calls=[];resolve=self.scope.resolve_worker
        def trace(conn,task,runner):calls.append(task['task_id']);return resolve(conn,task,runner)
        def refused(cur,row,*args):
            result=original(cur,row,*args)
            if row['card_id']=='C-one':raise AuthorityRefused('dispatcher_task_fenced')
            return result
        with patch.object(self.store,'_admit',side_effect=refused),patch.object(self.scope,'resolve_worker',side_effect=trace):
            self.assertEqual(self.claim('host-b')['card_id'],'C-two')
        self.assertEqual(self.row('C-one'),before)
        self.assertEqual(calls.count(self.tid),1)  # no final check survives rolled-back candidate
        self.assertEqual(float(self.sql('SELECT sum(reserved) AS n FROM guild.mc_delegation_reservations')[0]['n']),.25)

    def test_successful_checks_survive_until_after_claim_binding(self):
        self.pair();original=self.store._bind
        def expire(cur,*args):
            result=original(cur,*args)
            cur.execute("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()-interval '1 second' WHERE installation=%s AND subject->>'task_id'=%s",(self.pin.installation,self.second))
            return result
        with patch.object(self.store,'_bind',side_effect=expire):
            with self.assertRaisesRegex(ValueError,'qualification'):
                self.claim('host-b',claim_id=str(uuid4()),held=[])
        self.assertEqual(self.row('C-two')['generation'],0)
        self.assertEqual(self.sql('SELECT count(*) AS n FROM guild.mc_delegation_reservations')[0]['n'],0)

    def test_fresh_fence_and_global_quarantine_classification(self):
        from tests.partnership.synth import cmd
        self.pair();task=self.svc.get('task',self.tid,'tok-principal')
        result=self.svc.submit(cmd('task.assign','task',self.tid,dict(role='holder',seat='cos',reason='new holder'),expected=task['revision']),'tok-mc')
        self.assertEqual(result['outcome'],'accepted')
        before=self.row('C-one');self.assertEqual(self.claim('host-b')['card_id'],'C-two');self.assertEqual(self.row('C-one'),before)
        self.sql('UPDATE guild.mc_installations SET active=false WHERE installation=%s',(self.pin.installation,))
        with self.assertRaisesRegex(ValueError,'quarantined'):self.claim('host-a')

    def test_own_retry_still_precedes_fresh_work(self):
        self.pair(second_host='host-a');first=self.claim('host-a');env=first['envelope']
        self.assertEqual(cards_fixture.Cards.result(self,env,status='failed',detail={'exit_code':1},runner='host-a:runner')['code'],'retry')
        again=self.claim('host-a')
        self.assertEqual(again['card_id'],'C-one');self.assertEqual(again['envelope']['generation'],2)
        self.assertEqual(self.row('C-two')['generation'],0)

    def test_handover_window_also_advances_past_stopped_owned_retries(self):
        from decimal import Decimal
        self.pair(second_host='host-a',first_cards=17)
        self.store.authority=replace(self.store.authority,routes=MappingProxyType({'fakework':replace(self.store.authority.routes['fakework'],per_day=Decimal(10))}))
        envelopes=[self.claim('host-a')['envelope'] for _ in range(17)]
        for env in envelopes:self.assertEqual(cards_fixture.Cards.result(self,env,status='failed',detail={'exit_code':1},runner='host-a:runner')['code'],'retry')
        self.stop()
        self.assertIsNone(self.claim('host-a'))
        self.assertEqual(self.claim('host-a')['card_id'],'C-two')
        rows=self.sql("SELECT generation,state,reservation FROM guild.mc_delegations WHERE card_id<>'C-two'")
        self.assertTrue(all(r['generation']==2 and r['state']=='queued' and r['reservation']['reserved']==.125 for r in rows))

    def test_empty_queue_cannot_grow_paging_hints_past_bound(self):
        self.pair()
        for host in ('host-a','host-b'):
            env=self.claim(host)['envelope']
            self.assertEqual(cards_fixture.Cards.result(self,env,runner=host+':runner')['state'],'accepted')
        self.store._scan_after={str(i):i for i in range(1024)}
        self.store._handover_after={str(i):i for i in range(1024)}
        self.assertIsNone(self.claim('host-a'))
        self.assertLessEqual(len(self.store._scan_after),1024)
        self.assertLessEqual(len(self.store._handover_after),1024)
        self.assertNotIn('host-a:runner',self.store._scan_after)

    def test_wrap_at_last_query_slot_resumes_at_queue_start_next_poll(self):
        self.pair(first_host='host-b')
        self.store._scan_after['host-b:runner']=self.sql('SELECT max(queue_seq) AS n FROM guild.mc_delegations')[0]['n']
        with patch.object(store_module,'CLAIM_SCAN',1):
            self.assertIsNone(self.claim('host-b'))
            self.assertNotIn('host-b:runner',self.store._scan_after)
            self.assertEqual(self.claim('host-b')['card_id'],'C-one')
