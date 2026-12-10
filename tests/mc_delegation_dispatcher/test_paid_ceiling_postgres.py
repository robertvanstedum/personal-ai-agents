"""Synthetic bound-root accounting kernel; journal lineage issuer remains unimplemented."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import sys
from types import MappingProxyType
import unittest
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'tests/minimoi_actions'),str(Path(__file__).parent)]
from postgres_fixture_support import DSN,PostgresFixture
from test_dispatcher_v2_postgres import AUTH,GRANTS
import test_dispatcher_v2_postgres as fixtures
from core.mc_delegation_dispatcher.store import DispatcherStore,Route,PAID_FALLBACK_ROUTE,route_refusal,Judgment

ROUTE=Route('usd',('fakework',),Decimal(100),Decimal(10),False)
PAID=replace(AUTH,launch_closure='verified',routes=MappingProxyType({PAID_FALLBACK_ROUTE:ROUTE}))


@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class PaidCeiling(PostgresFixture,unittest.TestCase):
    migrations=('core/mc_delegation_dispatcher/sql/001_delegations.sql',
        'core/mc_delegation_dispatcher/sql/002_host_runtime_v2.sql',
        'core/minimoi_actions/sql/004_action_receipts.sql','core/minimoi_actions/sql/005_action_grants.sql',
        'core/mc_delegation_dispatcher/sql/003_task_fences.sql','core/mc_delegation_dispatcher/sql/004_paid_root_reference.sql')
    sql=fixtures.DispatcherV2.sql
    db_now=fixtures.DispatcherV2.db_now
    grant=fixtures.DispatcherV2.grant
    subject=staticmethod(fixtures.DispatcherV2.subject)
    item=fixtures.DispatcherV2.item

    def setUp(self):
        self.sql('TRUNCATE guild.mc_delegations,guild.mc_delegation_events,guild.mc_delegation_reservations,guild.mc_task_operations,guild.mc_action_grants CASCADE')
        self.store=DispatcherStore(self.connect,principal='robert',environment='dev',authority=PAID,grants=GRANTS)
        self.n,self.grant_of=0,{}
        # Accounting-kernel fixtures only. Product provider gate stays closed.
        from unittest.mock import patch
        self.provider_patch=patch.object(self.store,'_paid_invocation_refusal',return_value=None)
        self.provider_patch.start();self.addCleanup(self.provider_patch.stop)

    def candidate(self,amount,root='root',card=None,bind=True):
        job=self.item(PAID_FALLBACK_ROUTE,float(amount))
        if bind:
            card=card or 'card-'+uuid4().hex
            self.sql('UPDATE guild.mc_delegations SET card_id=%s WHERE job_id=%s',(card,job))
            if not self.sql('SELECT 1 FROM guild.mc_task_operations WHERE card_id=%s',(card,)):
                # Synthetic trusted-adapter fixture only. No product API accepts
                # these references; actual journal integration stays BLOCKED.
                self.sql('''INSERT INTO guild.mc_task_operations
                    (principal,environment,operation_id,kind,task_id,digest,fence,card_id,applied,budget_root_task_id,budget_lineage_ref)
                    VALUES ('robert','dev',%s,'admit_bundle',%s,'synthetic',0,%s,true,%s,'synthetic-journal-root-proof')''',
                    ('op-'+uuid4().hex,root,card,root))
            from core.mc_delegation_dispatcher.store import _row_subject
            row=self.sql('SELECT * FROM guild.mc_delegations WHERE job_id=%s',(job,))[0]
            gid=self.grant(_row_subject(row))
            self.sql('UPDATE guild.mc_delegations SET grant_id=%s WHERE job_id=%s',(gid,job))
        return job

    def allocate(self,job):
        with self.store._tx() as cur:
            cur.execute('SELECT * FROM guild.mc_delegations WHERE job_id=%s FOR UPDATE',(job,))
            row=cur.fetchone();amount=Decimal(str(row['reservation']['requested']))
            hold,day=self.store._reserve(cur,PAID_FALLBACK_ROUTE,ROUTE,amount,item=row)
            if hold is None:
                cur.execute("UPDATE guild.mc_delegations SET state='claimed', reservation=%s::jsonb WHERE job_id=%s",
                    (json.dumps(dict(requested=float(amount),reserved=float(amount),unit='usd',day=day.isoformat())),job))
            return hold

    def closed(self,job,*,state='settled',finished='yesterday',released='yesterday',observed=0.01):
        self.sql("""UPDATE guild.mc_delegations SET state='cancelled',finished_at=
            date_trunc('day',clock_timestamp() AT TIME ZONE 'America/Chicago') AT TIME ZONE 'America/Chicago'
            + %s::interval,reservation=reservation || %s::jsonb,
            facts=jsonb_build_object('released_at',
              date_trunc('day',clock_timestamp() AT TIME ZONE 'America/Chicago') AT TIME ZONE 'America/Chicago'
              + %s::interval) WHERE job_id=%s""",
            ('-1 second' if finished=='yesterday' else '1 second',json.dumps({'state':state,'observed':observed}),
             '-1 second' if released=='yesterday' else '1 second',job))

    def fill(self,n=5):
        jobs=[self.candidate(2,root='root-'+str(i)) for i in range(n)]
        for job in jobs: self.assertIsNone(self.allocate(job))
        return jobs

    def test_root_lifetime_across_cards_steps_and_lower_usage(self):
        a=self.candidate(1.99);self.assertIsNone(self.allocate(a));self.closed(a)
        b=self.candidate(.01);self.assertIsNone(self.allocate(b))
        self.assertEqual(self.allocate(self.candidate(.0001)),'paid_task_lifetime_cap')

    def test_an_amount_the_broker_recorded_as_text_still_counts(self):
        # As paid_completion writes them: a settled charge, and a call cancelled before it started.
        for root,observed in (('a','0.0004'),('b','0')):
            job=self.candidate(1.9,root=root);self.assertIsNone(self.allocate(job));self.closed(job,observed=observed)
        self.assertIsNone(self.allocate(self.candidate(.1,root='a')))
        self.assertEqual(self.allocate(self.candidate(.2,root='b')),'paid_task_lifetime_cap')
        for observed,code in (('2','paid_observed_overrun'),('NaN','paid_history_invalid'),('-1','paid_history_invalid'),('much','paid_history_invalid')):
            self.closed(job,observed=observed);self.assertEqual(self.allocate(self.candidate(.01,root='new')),code)

    def test_two_workers_compete_for_last_daily_cents(self):
        self.fill(4)
        self.assertIsNone(self.allocate(self.candidate(1.99,root='near')))
        jobs=[self.candidate(.01,root='last-'+str(i)) for i in range(2)]
        with ThreadPoolExecutor(2) as pool: results=list(pool.map(self.allocate,jobs))
        self.assertEqual(results.count(None),1)
        self.assertEqual(results.count('paid_staging_daily_cap'),1)

    def test_unfinished_unknown_kept_unreported_persist_across_midnight(self):
        jobs=self.fill()
        for job,state in zip(jobs,['usage_unknown','kept','unreported','settled','settled']):
            self.closed(job,state=state,released='today' if state=='settled' else 'yesterday')
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_staging_daily_cap')

    def test_confirm_stopped_today_on_yesterday_kept_counts_today(self):
        jobs=self.fill()
        for job in jobs: self.closed(job,state='kept')
        for job in jobs:
            with self.store._tx() as cur:
                cur.execute('SELECT * FROM guild.mc_delegations WHERE job_id=%s FOR UPDATE',(job,))
                row=cur.fetchone();row['reservation']['kept']='children_unconfirmed'
                self.store._confirm_stopped(cur,row)
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_staging_daily_cap')

    def test_latest_finish_not_earlier_release_controls_day(self):
        for job in self.fill(): self.closed(job,finished='today',released='yesterday')
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_staging_daily_cap')

    def test_missing_or_malformed_closure_counts_indefinitely(self):
        for job in self.fill(): self.closed(job)
        self.sql("UPDATE guild.mc_delegations SET facts=jsonb_build_object('released_at','broken')")
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_staging_daily_cap')

    def test_safely_closed_yesterday_releases_day_but_not_lifetime(self):
        for job in self.fill(): self.closed(job)
        self.assertIsNone(self.allocate(self.candidate(.1,root='new')))
        self.assertEqual(self.allocate(self.candidate(.1,root='root-0')),'paid_task_lifetime_cap')

    def test_retry_or_reclaim_checks_existing_allocation_once(self):
        job=self.candidate(2);self.assertIsNone(self.allocate(job))
        self.sql("UPDATE guild.mc_delegations SET reservation=reservation || '{\"reserved\":0.1,\"spent\":1.9}',generation=generation+3 WHERE job_id=%s",(job,))
        with self.store._tx() as cur:
            cur.execute('SELECT * FROM guild.mc_delegations WHERE job_id=%s',(job,));row=cur.fetchone()
            self.store._lock_route(cur,PAID_FALLBACK_ROUTE)
            for _ in range(3): self.assertIsNone(self.store._paid_ceiling(cur,row,Decimal(0)))
        self.assertEqual(self.allocate(self.candidate(.01)),'paid_task_lifetime_cap')

    def test_unmapped_standalone_fails_closed(self):
        self.assertEqual(self.allocate(self.candidate(.1,bind=False)),'paid_root_unverified')

    def test_conflicting_card_mapping_refused(self):
        job=self.candidate(.1,card='same')
        self.sql("INSERT INTO guild.mc_task_operations SELECT principal,environment,'other',kind,task_id,digest,fence,card_id,dead_through,applied,recorded_at,NULL,NULL,budget_root_task_id,budget_lineage_ref FROM guild.mc_task_operations")
        self.assertEqual(self.allocate(job),'paid_root_unverified')

    def test_reference_reparent_and_root_reset_refused(self):
        self.candidate(.1)
        with self.assertRaises(Exception): self.sql("UPDATE guild.mc_task_operations SET task_id='new',budget_root_task_id='new'")
        with self.assertRaises(Exception): self.sql("UPDATE guild.mc_task_operations SET budget_root_task_id=NULL,budget_lineage_ref=NULL")
        with self.assertRaises(Exception): self.sql("DELETE FROM guild.mc_task_operations")

    def test_second_paid_route_and_paid_judgment_refused(self):
        other=replace(PAID,routes=MappingProxyType({PAID_FALLBACK_ROUTE:ROUTE,'other':ROUTE}))
        self.assertEqual(route_refusal(other,PAID_FALLBACK_ROUTE,'fakework')['code'],'paid_route_configuration_conflict')
        self.assertEqual(route_refusal(other,'other','fakework')['code'],'paid_route_not_allowed')
        judge=Judgment('judge','usd',10,Decimal(10),Decimal(1),2,2)
        self.store.authority=replace(PAID,judgment=judge)
        self.assertEqual(self.store.reserve_judgment(trigger={},items=[str(uuid4())],by='robert')['code'],'paid_judgment_not_allowed')

    def test_repeatable_read_refused(self):
        job=self.candidate(.1)
        from psycopg2.extras import RealDictCursor
        # Test the paid kernel's own guard using a borrowed isolated transaction;
        # the dispatcher now rejects this isolation at its common entry too.
        with self.connect() as conn:
            conn.set_session(isolation_level='REPEATABLE READ')
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute('SELECT * FROM guild.mc_delegations WHERE job_id=%s',(job,));row=cur.fetchone()
                self.assertEqual(self.store._paid_ceiling(cur,row,Decimal('.1')),'paid_isolation_required')

    def test_same_root_across_principals_cannot_reset_lifetime(self):
        job=self.candidate(2);self.assertIsNone(self.allocate(job))
        candidate=self.candidate(.01,bind=False)
        # Separate principal, same trusted root, new immutable admission identity.
        self.sql("UPDATE guild.mc_delegations SET principal_id='second',card_id='new-principal-card' WHERE job_id=%s",(candidate,))
        self.sql("""INSERT INTO guild.mc_task_operations
            (principal,environment,operation_id,kind,task_id,digest,fence,card_id,applied,budget_root_task_id,budget_lineage_ref)
            VALUES ('second','dev','second-op','admit_bundle','root','synthetic',0,'new-principal-card',true,'root','synthetic')""")
        self.assertEqual(self.allocate(candidate),'paid_task_lifetime_cap')

    def test_daily_total_includes_other_principals(self):
        self.fill()
        candidate=self.candidate(.01,bind=False)
        self.sql("UPDATE guild.mc_delegations SET principal_id='second',card_id='other-principal-card' WHERE job_id=%s",(candidate,))
        self.sql("""INSERT INTO guild.mc_task_operations
            (principal,environment,operation_id,kind,task_id,digest,fence,card_id,applied,budget_root_task_id,budget_lineage_ref)
            VALUES ('second','dev','second-op','admit_bundle','other-root','synthetic',0,'other-principal-card',true,'other-root','synthetic')""")
        self.assertEqual(self.allocate(candidate),'paid_staging_daily_cap')

    def test_route_wait_cannot_renew_or_dispatch_expired_lease(self):
        from unittest.mock import patch
        import threading,time
        for action in ('renew','effect'):
            with self.subTest(action=action):
                job=self.candidate(.1,root=action);self.assertIsNone(self.allocate(job))
                self.sql("UPDATE guild.mc_delegations SET runner_id='mac-a',generation=1,lease_until=clock_timestamp()+interval '300 milliseconds' WHERE job_id=%s",(job,))
                rid=str(self.sql('SELECT request_id FROM guild.mc_delegations WHERE job_id=%s',(job,))[0]['request_id'])
                entered=threading.Event();original=self.store._lock_route
                def locked(cur,route):
                    entered.set();return original(cur,route)
                def attempt():
                    if action=='renew': return self.store._renew_v2(rid,1,'mac-a')
                    with self.store._tx() as cur:
                        row=self.store._item(cur,rid)
                        return self.store._effect_refusal(cur,row,'mac-a',1,'prepare',str(uuid4()))
                with self.store._tx() as held:
                    original(held,PAID_FALLBACK_ROUTE)
                    with patch.object(self.store,'_lock_route',side_effect=locked):
                        pool=ThreadPoolExecutor(1);future=pool.submit(attempt)
                        self.assertTrue(entered.wait(2));time.sleep(.4)
                        held.connection.commit()
                        answer=future.result(timeout=5);pool.shutdown()
                self.assertEqual(answer,False if action=='renew' else 'lease_lapsed')

    def test_route_wait_rechecks_expiring_grant_with_live_lease(self):
        from unittest.mock import patch
        from core.mc_delegation_dispatcher.store import _row_subject
        import threading,time
        for action in ('renew','effect','admit','resume-budget'):
            with self.subTest(action=action):
                job=self.candidate(.1,root=action)
                if action!='admit': self.assertIsNone(self.allocate(job))
                row=self.sql('SELECT * FROM guild.mc_delegations WHERE job_id=%s',(job,))[0]
                gid=self.grant(_row_subject(row),seconds=.3)
                self.sql("UPDATE guild.mc_delegations SET grant_id=%s,runner_id='mac-a',generation=1,lease_until=clock_timestamp()+interval '60 seconds' WHERE job_id=%s",(gid,job))
                rid=str(row['request_id']);entered=threading.Event();original=self.store._lock_route
                def locked(cur,route): entered.set();return original(cur,route)
                def attempt():
                    if action=='renew': return self.store._renew_v2(rid,1,'mac-a')
                    with self.store._tx() as cur:
                        row=self.store._item(cur,rid)
                        if action=='admit': return self.store._admit(cur,row,'mac-a',None)
                        if action=='resume-budget': return self.store._budget_refusal(cur,row)
                        return self.store._effect_refusal(cur,row,'mac-a',1,'prepare',str(uuid4()))
                with self.store._tx() as held:
                    original(held,PAID_FALLBACK_ROUTE)
                    with patch.object(self.store,'_card_refusal',return_value=None),patch.object(self.store,'_lock_route',side_effect=locked):
                        pool=ThreadPoolExecutor(1);future=pool.submit(attempt)
                        try:
                            self.assertTrue(entered.wait(2));time.sleep(.4)
                        finally:
                            held.connection.commit()
                        try: answer=future.result(timeout=5)
                        finally: pool.shutdown()
                self.assertEqual(answer,False if action=='renew' else None if action=='admit' else 'grant_expired')
                if action=='admit':
                    res=self.sql('SELECT reservation FROM guild.mc_delegations WHERE job_id=%s',(job,))[0]['reservation']
                    self.assertNotIn('reserved',res)
                    self.assertEqual(res['held'],'grant_expired')

    def test_reported_overrun_closes_envelope_even_after_day_settlement(self):
        job=self.candidate(1);self.assertIsNone(self.allocate(job));self.closed(job)
        self.sql("UPDATE guild.mc_delegations SET reservation=reservation || '{\"observed\":5}' WHERE job_id=%s",(job,))
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_observed_overrun')

    def test_retry_spend_plus_final_observation_cannot_exceed_original(self):
        job=self.candidate(1);self.assertIsNone(self.allocate(job));self.closed(job)
        self.sql("UPDATE guild.mc_delegations SET reservation=reservation || '{\"observed\":0.6,\"spent\":0.5}' WHERE job_id=%s",(job,))
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_observed_overrun')

    def test_settled_without_usage_evidence_remains_counted(self):
        for job in self.fill(): self.closed(job)
        self.sql("UPDATE guild.mc_delegations SET reservation=reservation-'observed'")
        self.assertEqual(self.allocate(self.candidate(.01,root='new')),'paid_staging_daily_cap')
