"""Actual TaskService/Journal + PG root bindings. No paid provider invocation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timezone
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT),str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
from postgres_fixture_support import DSN,PostgresFixture
import tests.partnership.synth as syn
from services.partnership_tasks.harness_port import HarnessDispatcher
from services.partnership_tasks.root_admission import JournalRootAdmission
from services.partnership_tasks.outbox import drain_once,DestinationUnreachable,HarnessRefused
from core.mc_delegation_dispatcher.store import DispatcherStore
from core.mc_delegation_dispatcher.cards import Catalogue
from test_cards_postgres import AUTH,GRANTS
from tests.partnership.test_harness_port_postgres import card,MIGRATIONS


@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class RootAdmissionTests(PostgresFixture,unittest.TestCase):
    migrations=(*MIGRATIONS,'core/mc_delegation_dispatcher/sql/004_paid_root_reference.sql')

    def setUp(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute('TRUNCATE guild.mc_delegations,guild.mc_delegation_runners,guild.mc_delegation_events,guild.mc_delegation_reservations,guild.mc_action_grants,guild.mc_task_operations,guild.mc_task_fences CASCADE')
        self.tmp=Path(tempfile.mkdtemp(prefix='root-lineage-'))
        self.addCleanup(shutil.rmtree,self.tmp)
        original=syn.cmd
        def devcmd(*args,**kwargs):
            kwargs['environment']='dev';return original(*args,**kwargs)
        patched=patch.object(syn,'cmd',side_effect=devcmd);patched.start();self.addCleanup(patched.stop)
        self.svc=syn.service(self.tmp/'journal',environment='dev',clock=lambda:datetime.now(timezone.utc).isoformat())
        self.flow=syn.Flow(self.svc);self.tid=self.flow.promoted_task()
        self.store=DispatcherStore(self.connect,principal='principal',environment='dev',authority=AUTH,grants=GRANTS)
        self.port=HarnessDispatcher(self.store,lambda op:self.svc.get('outbox',op,'tok-drainer'),owner='principal',
            root_admission=JournalRootAdmission(self.svc,'tok-drainer'))

    def request(self,op='OB-root-1',doc=None,task=None):
        task=task or self.tid;doc=doc or card('C-root-1');dg='sha256:'+Catalogue.load().compile(doc).digest
        t=self.svc.get('task',task,'tok-principal')
        result=self.svc.submit(syn.cmd('task.request_admission','task',task,dict(operation_id=op,bundle_digest=dg,
            bundle_ref=dict(store='harness',id=doc['card_id'],edition=None,digest=dg),fence_generation=t['fence_generation'],card=doc),expected=t['revision']),'tok-mc')
        self.assertEqual(result['outcome'],'accepted',result)
        self.assertEqual(syn.approve_admission(self.svc,op)['outcome'],'accepted')
        return dg

    def rows(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("SELECT operation_id,task_id,card_id,budget_root_task_id,budget_lineage_ref FROM guild.mc_task_operations WHERE applied AND kind='admit_bundle' ORDER BY operation_id")
            return cur.fetchall()

    def send(self,op='OB-root-1'):
        return drain_once(self.svc,'tok-drainer',self.port,op)

    def test_real_owner_approval_binds_root_and_duplicate_reuses_reference(self):
        dg=self.request();self.assertEqual(self.send(),'acknowledged')
        before=self.rows();self.assertEqual(before[0][1],before[0][3]);self.assertTrue(before[0][4].startswith('sha256:'))
        self.assertEqual(self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)['state'],'duplicate')
        self.assertEqual(self.rows(),before)
        self.assertEqual(self.store._paid_invocation_refusal(),'paid_provider_unqualified')

    def test_multiple_approved_cards_share_canonical_root(self):
        self.request();self.assertEqual(self.send(),'acknowledged')
        self.request('OB-root-2',card('C-root-2'));self.assertEqual(self.send('OB-root-2'),'acknowledged')
        self.assertEqual({r[3] for r in self.rows()},{self.tid});self.assertEqual(len(self.rows()),2)

    def test_lost_ack_lookup_preserves_binding_without_reissue(self):
        self.request();original=self.store.admit_card_for_task
        def lose(*a,**k): original(*a,**k);raise TimeoutError('synthetic lost ack')
        with patch.object(self.store,'admit_card_for_task',side_effect=lose): self.assertEqual(self.send(),'unknown')
        before=self.rows();self.assertEqual(len(before),1)
        self.assertEqual(self.send(),'acknowledged');self.assertEqual(self.rows(),before)

    def test_lost_request_absent_tombstone_and_fresh_approval_retry(self):
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        self.assertEqual(self.send(),'pending');self.assertEqual(self.rows(),[])
        with self.assertRaises(HarnessRefused): self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(syn.approve_admission(self.svc,'OB-root-1',event='SE-root-reapprove')['outcome'],'accepted')
        self.assertEqual(self.send(),'acknowledged');self.assertEqual(len(self.rows()),1)

    def test_conflicting_card_cannot_bind_second_operation(self):
        self.request();self.assertEqual(self.send(),'acknowledged')
        self.request('OB-root-2',card('C-root-1'))
        self.assertEqual(self.send('OB-root-2'),'refused');self.assertEqual(len(self.rows()),1)
        self.assertEqual(self.svc.get('outbox','OB-root-2','tok-drainer')['reason'],'lineage_card_conflict')

    def test_stop_before_admit_is_refused_even_without_destination_fence_send(self):
        dg=self.request()
        # Record attempt but suppress destination so Stop can interleave at the old gap.
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        result=self.flow.transition(self.tid,'canceled',reason='synthetic Stop',evidence=[syn.ref('records','stop')])
        self.assertEqual(result['outcome'],'accepted')
        with self.assertRaises(HarnessRefused): self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])

    def test_journal_guard_serializes_stop_with_database_commit(self):
        self.request();task=self.svc.get('task',self.tid,'tok-principal')
        # Attempt recording changes only outbox, so task revision remains stable.
        stop=syn.cmd('task.transition','task',self.tid,dict(to='canceled',reason='Stop',waiting=None,
            evidence_refs=[syn.ref('records','stop')],fence_generation=0),expected=task['revision'])
        entered,release=threading.Event(),threading.Event();original=self.store.admit_card_for_task
        def paused(*a,**k): entered.set();self.assertTrue(release.wait(4));return original(*a,**k)
        with ThreadPoolExecutor(2) as pool,patch.object(self.store,'admit_card_for_task',side_effect=paused):
            sending=pool.submit(self.send);self.assertTrue(entered.wait(3))
            stopping=pool.submit(self.svc.submit,stop,'tok-principal')
            try:
                self.assertFalse(stopping.done());self.assertEqual(self.rows(),[])
            finally: release.set()
            self.assertIn(sending.result(timeout=5),('acknowledged','unknown','fenced'))
            self.assertEqual(stopping.result(timeout=5)['outcome'],'accepted')
        self.assertEqual(len(self.rows()),1)

    def test_concurrent_repeated_admit_has_one_binding(self):
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        def send(): return self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)['state']
        with ThreadPoolExecutor(2) as pool: result=list(pool.map(lambda _:send(),range(2)))
        self.assertEqual(sorted(result),['admitted','duplicate']);self.assertEqual(len(self.rows()),1)

    def test_scope_principal_and_non_drainer_tokens_refused(self):
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        self.store.principal='foreign'
        with self.assertRaisesRegex(HarnessRefused,'lineage_scope_mismatch'):
            self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.store.principal='principal'
        self.port.root_admission=JournalRootAdmission(self.svc,'tok-mc')
        with self.assertRaisesRegex(HarnessRefused,'lineage_drainer_not_authenticated'):
            self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)

    def test_root_reparent_history_is_refused(self):
        from services.partnership_tasks.journal import Plan,Write
        from core.canonical_json import digest
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        task=self.svc.get('task',self.tid,'tok-principal')
        # Deliberately corrupt authority using privileged journal fixture writes;
        # restored parent=None must not erase the intermediate reparent history.
        for n,parent in enumerate(('TK-foreign',None)):
            changed={**task,'parent_ref':parent,'revision':task['revision']+n+1}
            self.svc.journal.run('corrupt-'+str(n),digest(changed),lambda c=changed:Plan([
                Write('tasks/'+self.tid+'.json',c)],c['revision'],'synthetic.corruption'))
        with self.assertRaises(HarnessRefused): self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])

    def test_actual_delegated_child_never_receives_root_budget_binding(self):
        t=self.svc.get('task',self.tid,'tok-principal')
        self.flow.ok(syn.cmd('task.delegate','task',self.tid,dict(child_task_id='TK-child',holder='worker-a',
            outcome='Synthetic child',done_when='Lead accepts',return_window=None,fence_generation=t['fence_generation']),
            expected=t['revision']),'tok-mc')
        self.request(task='TK-child')
        self.assertEqual(self.send(),'refused')
        self.assertEqual(self.svc.get('outbox','OB-root-1','tok-drainer')['reason'],'paid_child_task_refused')
        self.assertEqual(self.rows(),[])

    def test_packet_cannot_supply_root_and_borrowed_proof_expires(self):
        from core.mc_delegation_dispatcher.store import AuthorityRefused
        self.request();captured={};original=self.store.admit_card_for_task
        def capture(*args,**kwargs):
            captured.update(args=args,kwargs=kwargs);return original(*args,**kwargs)
        with patch.object(self.store,'admit_card_for_task',side_effect=capture):
            self.assertEqual(self.send(),'acknowledged')
        proof=captured['kwargs']['root_admission']
        for supplied in (proof,{'budget_root_task_id':'caller-selected-root'}):
            kwargs={**captured['kwargs'],'root_admission':supplied}
            with self.assertRaisesRegex(AuthorityRefused,'root_admission_invalid'):
                original(*captured['args'],**kwargs)
        self.assertEqual(self.rows()[0][3],self.tid)

    def test_wrong_binding_environment_refused(self):
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        self.store.environment='prod'
        with self.assertRaisesRegex(HarnessRefused,'lineage_scope_mismatch'):
            self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])

    def test_duplicate_binding_id_cannot_attribute_foreign_principal_history(self):
        from dataclasses import asdict
        from services.partnership_tasks.auth import Bindings
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        records=[]
        for token_hash,b in self.svc.bindings._by_hash.items():
            rec={k:sorted(v) if isinstance(v,frozenset) else v for k,v in asdict(b).items()}
            rec['token_sha256']=token_hash;records.append(rec)
        records.append({**records[0],'token_sha256':'f'*64,'principal':'foreign'})
        self.svc.bindings=Bindings(records)
        with self.assertRaisesRegex(HarnessRefused,'lineage_binding_id_ambiguous'):
            self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])

    def test_legacy_admission_cannot_remap_bound_card(self):
        from core.mc_delegation_dispatcher.store import AuthorityRefused
        self.request();captured={};original=self.store.admit_card_for_task
        def capture(*args,**kwargs): captured.update(args=args,kwargs=kwargs);return original(*args,**kwargs)
        with patch.object(self.store,'admit_card_for_task',side_effect=capture): self.assertEqual(self.send(),'acknowledged')
        kwargs={**captured['kwargs'],'task_id':'TK-foreign','root_admission':None}
        kwargs['approval']={**kwargs['approval'],'operation_id':'OB-legacy-remap'}
        with self.assertRaisesRegex(AuthorityRefused,'lineage_card_conflict'):
            original('OB-legacy-remap',captured['args'][1],**kwargs)
        self.assertEqual(len(self.rows()),1)

    def test_legacy_race_cannot_steal_card_during_trusted_commit(self):
        from core.mc_delegation_dispatcher.store import AuthorityRefused
        self.request();captured={};locked,release,legacy_started=threading.Event(),threading.Event(),threading.Event()
        original=self.store.admit_card_for_task;claim=self.store._claim_operation
        def capture(*args,**kwargs): captured.update(args=args,kwargs=kwargs);return original(*args,**kwargs)
        def pause(cur,op,*args,**kwargs):
            if op=='OB-root-1': locked.set();self.assertTrue(release.wait(4))
            return claim(cur,op,*args,**kwargs)
        def legacy():
            kwargs={**captured['kwargs'],'task_id':'TK-foreign','root_admission':None}
            kwargs['approval']={**kwargs['approval'],'operation_id':'OB-legacy-race'}
            legacy_started.set()
            try: original('OB-legacy-race',captured['args'][1],**kwargs)
            except AuthorityRefused as exc: return str(exc)
            return 'unexpectedly admitted'
        with ThreadPoolExecutor(2) as pool,patch.object(self.store,'admit_card_for_task',side_effect=capture),patch.object(self.store,'_claim_operation',side_effect=pause):
            sending=pool.submit(self.send);self.assertTrue(locked.wait(3))
            other=pool.submit(legacy)
            try:
                self.assertTrue(legacy_started.wait(2));self.assertFalse(other.done())
            finally: release.set()
            self.assertEqual(sending.result(timeout=5),'acknowledged')
            self.assertEqual(other.result(timeout=5),'lineage_card_conflict')
        self.assertEqual(len(self.rows()),1)

    def test_binding_rolls_back_when_card_write_fails(self):
        from core.mc_delegation_dispatcher.store import AuthorityRefused
        self.request()
        with patch.object(self.store,'_write',side_effect=AuthorityRefused('synthetic_write_failure')):
            self.assertEqual(self.send(),'refused')
        self.assertEqual(self.rows(),[])
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM guild.mc_task_operations WHERE operation_id='OB-root-1'")
            self.assertEqual(cur.fetchone(),(0,))

    def test_real_root_binding_cannot_activate_paid_invocation(self):
        from dataclasses import replace
        from decimal import Decimal
        from types import MappingProxyType
        from core.mc_delegation_dispatcher.store import Route,PAID_FALLBACK_ROUTE
        route=Route('usd',('fakework',),Decimal(10),Decimal(2),False)
        self.store.authority=replace(AUTH,launch_closure='verified',routes=MappingProxyType({PAID_FALLBACK_ROUTE:route}),judgment=None)
        doc=card('C-paid-root');doc['workers']['builder']['route']=PAID_FALLBACK_ROUTE
        self.request(doc=doc);self.assertEqual(self.send(),'acknowledged')
        with self.store._tx() as cur:
            cur.execute("SELECT * FROM guild.mc_delegations WHERE card_id='C-paid-root' FOR UPDATE")
            row=cur.fetchone()
            self.assertEqual(self.store._reserve(cur,PAID_FALLBACK_ROUTE,route,Decimal('.25'),item=row),
                             ('paid_provider_unqualified',None))
        self.assertEqual(self.rows()[0][3],self.tid)
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute('SELECT count(*) FROM guild.mc_delegation_reservations')
            self.assertEqual(cur.fetchone(),(0,))

    def test_expired_or_revoked_creator_remains_history_not_current_authority(self):
        from dataclasses import replace
        # Root creation/request were performed by CoS; fresh card and approval by
        # MC/current owner. Retain CoS identity but expire/revoke after its commits.
        key=next(k for k,b in self.svc.bindings._by_hash.items() if b.binding_id=='bind-cos')
        baseline=self.svc.bindings._by_hash[key]
        for field in ('expires_at','revoked_at'):
            with self.subTest(field=field):
                key=next(k for k,b in self.svc.bindings._by_hash.items() if b.binding_id=='bind-cos')
                self.svc.bindings._by_hash[key]=replace(baseline,**{field:self.svc._clock()})
                self.assertIsNone(self.svc.bindings.resolve('tok-cos',self.svc._clock()))
                op='OB-history-'+field
                self.request(op,card('C-history-'+field));self.assertEqual(self.send(op),'acknowledged')
                self.assertIsNone(self.svc.bindings.resolve('tok-cos',self.svc._clock()))
        self.assertEqual({r[3] for r in self.rows()},{self.tid})

    def test_historical_identity_field_change_and_backdated_revocation_refused(self):
        from dataclasses import replace
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        key=next(k for k,b in self.svc.bindings._by_hash.items() if b.binding_id=='bind-cos')
        old=self.svc.bindings._by_hash[key]
        for changed in (replace(old,seat='forged-seat'),replace(old,revoked_at='2000-01-01T00:00:00+00:00')):
            self.svc.bindings._by_hash[key]=changed
            with self.assertRaisesRegex(HarnessRefused,'lineage_origin_not_authenticated'):
                self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])

    def test_exact_owner_approval_still_requires_current_binding(self):
        from dataclasses import replace
        dg=self.request()
        with patch.object(self.port,'admit',side_effect=DestinationUnreachable): self.assertEqual(self.send(),'unknown')
        key=next(k for k,b in self.svc.bindings._by_hash.items() if b.binding_id=='bind-principal')
        self.svc.bindings._by_hash[key]=replace(self.svc.bindings._by_hash[key],revoked_at=self.svc._clock())
        with self.assertRaisesRegex(HarnessRefused,'lineage_origin_not_authenticated'):
            self.port.admit('OB-root-1',dg,task_id=self.tid,fence_generation=0,attempt=1)
        self.assertEqual(self.rows(),[])
