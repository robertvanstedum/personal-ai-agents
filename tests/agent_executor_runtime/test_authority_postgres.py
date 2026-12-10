"""Actual PG/Journal admission; physical closure is an EXPLICIT synthetic seam.

All runtime/session/observer identities are disposable fixture identities. No
provider, Docker, Linux qualification or installed product enrollment is claimed.
"""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import copy
import json
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
import test_executor_admission_postgres as base
import test_executor_directory_postgres as linked
import test_cards_postgres as cards_fixture
from core.mc_delegation_dispatcher.store import DispatcherStore,Authority
from core.mc_delegation_runner import commands
from core.mc_delegation_runner.container_backend import LaunchIntent,OperatorUnavailable,PROFILE,timestamp
from core.minimoi_actions.agent_directory import Card
from core.minimoi_actions.qualification import QualificationStore
from services.agent_coordinator.installed_admission import Requirement
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_runtime.authority import LaunchAuthority
from services.agent_executor_runtime.closure import RuntimeClosure
from services.agent_executor_runtime.configuration import OPERATION,TRANSPORT,RuntimeRefused


class RuntimeAuthorityTests(linked.DirectoryExecutorTests):
    def setUp(self):
        def requirement(proposal,mode,profile,image,adapter,config):
            return Requirement(proposal,mode,PROFILE,image,adapter,config)
        def card(*args,**kwargs):
            result=Card(*args,**kwargs);return replace(result,transport_ref=TRANSPORT)
        with patch.object(base,'Requirement',side_effect=requirement),patch.object(linked,'Card',side_effect=card):
            super().setUp()
        self.credential,_=self.issue()
        doc=copy.deepcopy(cards_fixture.TEST_VALUES);doc['launch_closure']='verified' # SYNTHETIC FIXTURE ONLY
        doc['routes']['claude-code.subscription']={'unit':'minutes','actors':['claude-code'],'per_day':30,'per_item':5,'supervised_only':False}
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=self.executor.scope,principal='principal',environment='dev',
            authority=Authority.parse(doc),grants=cards_fixture.GRANTS)
        self.scope=self.executor.scope;self.port.store=self.store
        self.scope.activate(self.connect)
        review={'schema':'minimoi.card.v1','card_id':'C-root-1','class':'review','class_version':1,
            'repository':'personal-ai-agents','ref':'a'*40,
            'workers':{'reviewer':{'actor':'claude-code','route':'claude-code.subscription','amount':'1','cost_cap_usd':'1'}},
            'briefs':{'review':'Inspect retained source.'},'attempts':1,'step_deadline_s':3600}
        self.request(doc=review);self.assertEqual(self.send(),'acknowledged')
        caps=['repo:personal-ai-agents','scope:research','actor:claude-code']
        self.store.heartbeat('host-a:runner','online',caps,protocol=2,facts=cards_fixture.facts('host-a',roles=['worker']))
        self.claim=self.store.claim('host-a:runner',caps,protocol=2);self.assertIsNotNone(self.claim)
        with self.connect() as c:self.directory.activate_cutover(c,self.pin,legacy_drained=True)
        profile=Profile('principal','personal-ai-agents','a'*40,'sha256:'+'1'*64,'sha256:'+'4'*64,
            'sha256:'+'2'*64,'sha256:'+'3'*64,'sha256:'+'5'*64,'checkout','worker','relay')
        ownership=Store(self.secure/'ownership')
        closure=RuntimeClosure(str(self.secure),profile,'host-a','fixture-operator')
        seam=patch.object(RuntimeClosure,'verify',lambda self:self);seam.start();self.addCleanup(seam.stop)
        clock=SimpleNamespace(now=lambda:datetime.now(timezone.utc))
        self.authority=LaunchAuthority(store=self.store,admissions=self.executor,profile=profile,ownership=ownership,closure=closure,
            clock=clock,host_id='host-a',output_limit_bytes=1024,clock_bound_s=.1)
        env=self.claim['envelope']
        self.intent=LaunchIntent(str(uuid4()),env['request_id'],env['generation'],'principal','dev',PROFILE,profile.digest,
            env['repository'],env['ref'],commands.PREAMBLE+env['brief'],env['deadline'],60000,1024)

    def tearDown(self):
        # Privileged disposable fixture cleanup only, never a product rollback.
        with self.connect() as c,c.cursor() as cur:
            cur.execute('ALTER TABLE guild.mc_agent_directory_cutovers DISABLE TRIGGER USER')
            cur.execute('DELETE FROM guild.mc_agent_directory_cutovers WHERE installation=%s',(self.pin.installation,))
            cur.execute('ALTER TABLE guild.mc_agent_directory_cutovers ENABLE TRIGGER USER')
        super().tearDown()

    def test_current_database_lease_replaces_original_claim_timestamp(self):
        self.sql("UPDATE guild.mc_delegations SET lease_until=clock_timestamp()+interval '1 second' WHERE request_id=%s",(self.intent.request_id,))
        before=self.sql('SELECT lease_until FROM guild.mc_delegations WHERE request_id=%s',(self.intent.request_id,))[0]['lease_until']
        checked=self.authority.check(self.intent,renew=True)
        actual=self.sql('SELECT lease_until FROM guild.mc_delegations WHERE request_id=%s',(self.intent.request_id,))[0]['lease_until']
        self.assertEqual(checked.db_lease_until,actual)
        self.assertGreater(checked.valid_until,before+timedelta(seconds=30))
        self.assertLess(checked.valid_until,actual)
        self.assertEqual(checked.task_id,self.tid)
        self.assertEqual(self.intent.cap_ms,60000)

    def test_slow_authority_roundtrip_and_local_clock_jump_never_permit(self):
        import services.agent_executor_runtime.authority as authority_module
        ticks=iter((10.0,13.0))
        with patch.object(authority_module,'time',SimpleNamespace(monotonic=lambda:next(ticks))):
            with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)
        self.authority.clock.now=lambda:datetime.now(timezone.utc)+timedelta(seconds=5)
        with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)

    def test_exact_profile_intent_and_card_step_required(self):
        for changed in (replace(self.intent,generation=2),replace(self.intent,commit='b'*40),
                        replace(self.intent,brief=self.intent.brief+' altered'),replace(self.intent,output_limit_bytes=2048),
                        replace(self.intent,cap_ms=60001)):
            with self.assertRaises((ValueError,OperatorUnavailable)):
                self.authority.check(changed,renew=False)
        self.sql("UPDATE guild.mc_delegations SET step='wrong-step' WHERE request_id=%s",(self.intent.request_id,))
        with self.assertRaises(ValueError):self.authority.check(self.intent,renew=False)

    def test_same_card_tampered_template_refused(self):
        self.sql("UPDATE guild.mc_delegations SET brief=brief||' tampered' WHERE request_id=%s",(self.intent.request_id,))
        with self.assertRaises(ValueError):self.authority.check(self.intent,renew=False)

    def test_same_card_wrong_scope_refused(self):
        self.sql("UPDATE guild.mc_delegations SET scope='build' WHERE request_id=%s",(self.intent.request_id,))
        with self.assertRaises(ValueError):self.authority.check(self.intent,renew=False)

    def test_wrong_host_and_cancel_refuse(self):
        self.sql("UPDATE guild.mc_delegation_runners SET host_id='host-b' WHERE runner_id='host-a:runner'")
        with self.assertRaises(ValueError):self.authority.check(self.intent,renew=False)
        self.sql("UPDATE guild.mc_delegation_runners SET host_id='host-a' WHERE runner_id='host-a:runner'")
        self.sql('UPDATE guild.mc_delegations SET cancel_requested=true WHERE request_id=%s',(self.intent.request_id,))
        with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)

    def test_revoked_parent_and_expired_qualification_never_permit(self):
        with self.connect() as c:self.directory.revoke(c,self.pin,'principal',self.parent.identity.enrollment_session_id)
        with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)

    def test_expired_task_credential_never_permits(self):
        self.sql("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",(self.credential.credential_id,))
        with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)

    def test_qualification_expiry_bounds_actual_lease(self):
        self.sql("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()+interval '15 seconds' WHERE qualification_ref=%s",(self.who.qualification_ref,))
        checked=self.authority.check(self.intent,renew=True)
        self.assertLess(checked.valid_until,checked.db_checked_at+timedelta(seconds=15))
        self.assertGreater(checked.db_lease_until,checked.valid_until)
        self.sql("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()-interval '1 second' WHERE qualification_ref=%s",(self.who.qualification_ref,))
        self.assertFalse(self.authority.qualified(self.authority.profile,self.intent))

    def test_exact_directory_operation_refused_after_card_replacement(self):
        with self.connect() as c:
            old=self.directory.read_card(c,self.pin,'principal',self.seat,1,read_scopes=('personal',))['card']
            for field in ('work_kinds','operations','scopes'):old[field]=tuple(old[field])
            self.directory.put_card(c,self.pin,'principal',self.seat,replace(Card(**old),label='Replacement'),request_id=str(uuid4()),expected_version=1)
        with self.assertRaises(OperatorUnavailable):self.authority.permit(self.intent)

    def test_unknown_prior_allocation_cannot_authorize_another_generation(self):
        old=replace(self.intent,launch_id=str(uuid4()))
        self.authority.ownership.insert(old.launch_id,dict(intent=vars(old),terminal=None))
        with self.assertRaises(ValueError):self.authority.check(self.intent,renew=False)

    def test_an_earlier_launch_that_never_ran_used_nothing(self):
        later=replace(self.intent,generation=2,launch_id=str(uuid4()));row=dict(reservation={'attempts':[]})
        old=replace(self.intent,launch_id=str(uuid4()))
        ended=dict(state='terminated',containers=[],operator_boot_id='b',started_ns=None,ended_ns=None)
        self.authority.ownership.insert(old.launch_id,dict(intent=vars(old),boot='b',terminal=ended))
        self.assertEqual(self.authority._prior_usage(row,later),0)
        self.authority.ownership.update(old.launch_id,lambda r:r['terminal'].update(containers=[dict(exit_code=-1),dict(exit_code=137)]))
        with self.assertRaisesRegex(ValueError,'prior_usage_unknown'):self.authority._prior_usage(row,later)      # one of them ran, time unknown

    def test_after_the_switch_a_runner_without_enrollment_cannot_report_on_open_work(self):
        """It could name the executor's own runner id and generation: the old door takes those from the caller."""
        rid,gen=self.intent.request_id,self.intent.generation
        old=DispatcherStore(self.connect,principal='principal',environment='dev',authority=self.store.authority,grants=cards_fixture.GRANTS)
        first=DispatcherStore(self.connect,principal='principal',environment='dev')          # version 1 only
        def report(store,eid):
            return store.result(rid,gen,event_id=eid,status='completed',artifacts=[],detail={},output_text='forged',protocol=2,
                runner_id='host-a:runner',at=datetime.now(timezone.utc).isoformat(),route='claude-code.subscription',
                usage={'amount':1,'unit':'minutes','children_stopped':True})
        read=lambda:(self.sql('SELECT * FROM guild.mc_delegations WHERE request_id=%s',(rid,)),
                     self.sql('SELECT count(*) AS n FROM guild.mc_delegation_events WHERE item_id=%s',(rid,)))
        before=read();refused='dispatcher_enrollment_required'
        self.assertEqual(report(old,str(uuid4()))['code'],refused)
        self.assertEqual(first.result(rid,gen,event_id=str(uuid4()),status='completed',artifacts=[],detail={})['code'],refused)
        self.assertEqual(old.reconcile('host-a:runner',rid,gen,{'child':'frozen','checkpoint':None},[])['code'],refused)
        for step in ({'op':'prepare'},{'op':'finish','state':'unknown','evidence':None,
                     'lease':{'receipt_generation':1,'token':'t'*43,'mode':'execute'}}):
            self.assertEqual(old.effect('host-a:runner',rid,gen,{'key':'k','grant_id':str(uuid4()),
                'request':{'operation':'fixture.write','operation_version':1,'arguments':{}},**step})['code'],refused)
        # Nor speak for it: not that it stopped, which would pause its work and show it as held, and not that it is there.
        runner=lambda:self.sql('SELECT * FROM guild.mc_delegation_runners WHERE runner_id=%s',('host-a:runner',))
        there=runner();self.assertTrue(there)
        for announced in ('stopped','online'):
            with self.assertRaisesRegex(ValueError,refused):
                old.heartbeat('host-a:runner','stopped',['actor:claude-code'],protocol=2,facts=cards_fixture.facts('host-a',announced=announced))
        with self.assertRaisesRegex(ValueError,refused):first.heartbeat('host-a:runner','online',{})
        self.assertEqual((read(),runner()),(before,there))
        old.heartbeat('host-z:runner','online',['actor:claude-code'],protocol=2,facts=cards_fixture.facts('host-z'))   # its own name it may
        eid=str(uuid4());self.assertEqual(report(self.store,eid)['state'],'accepted')     # the executor itself still can
        self.assertEqual(report(old,str(uuid4()))['code'],'different_result_already_recorded')

    def test_after_the_switch_nobody_else_speaks_for_paused_work_or_pauses_work_claimed_in_between(self):
        rid=self.intent.request_id
        old=DispatcherStore(self.connect,principal='principal',environment='dev',authority=self.store.authority,grants=cards_fixture.GRANTS)
        first=DispatcherStore(self.connect,principal='principal',environment='dev')
        say=lambda store,announced:store.heartbeat('host-a:runner',announced,['actor:claude-code'],protocol=2,
                                                   facts=cards_fixture.facts('host-a',announced=announced))
        item=lambda:self.sql('SELECT * FROM guild.mc_delegations WHERE request_id=%s',(rid,))
        runner=lambda:self.sql('SELECT * FROM guild.mc_delegation_runners WHERE runner_id=%s',('host-a:runner',))
        before=item()
        with patch.object(DispatcherStore,'_not_for_enrolled',lambda *a:None):say(old,'stopped')   # the claim came after the check
        self.assertEqual(item(),before)
        say(self.store,'stopped')                                                     # the executor itself says goodbye
        self.assertEqual(item()[0]['state'],'paused')
        left=(item(),runner())
        for speak in (lambda:say(old,'online'),lambda:say(old,'stopped'),lambda:first.heartbeat('host-a:runner','online',{})):
            with self.assertRaisesRegex(ValueError,'dispatcher_enrollment_required'):speak()
        self.assertEqual((item(),runner()),left)

# Reuse actual fixture construction, not its unrelated inherited test cases.
for name in dir(linked.DirectoryExecutorTests):
    if name.startswith('test_') and name not in RuntimeAuthorityTests.__dict__:
        setattr(RuntimeAuthorityTests,name,None)
