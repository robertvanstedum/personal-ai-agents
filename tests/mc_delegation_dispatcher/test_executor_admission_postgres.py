"""Actual authorities; only synthetic runtime identity and observer evidence."""
from dataclasses import asdict,replace
from datetime import datetime,timedelta,timezone
from pathlib import Path
from uuid import uuid4
import json
import unittest
from unittest.mock import patch

import test_scoped_execution_postgres as scoped_fixture
from postgres_fixture_support import DSN,PostgresFixture
from core.minimoi_actions.context import ActionContext,ActionContractError
from core.minimoi_actions.binding_store import BindingStore,RegistryUnavailable
from core.minimoi_actions.enrollment import Subject,EnrollmentStore
from core.minimoi_actions.qualification import QualificationStore
from core.mc_delegation_dispatcher.scoped_execution import assignment_ref
from core.mc_delegation_dispatcher.store import DispatcherStore,AuthorityRefused
from core.mc_tools import policy as policy_module
from services.agent_coordinator.executor_admission import ExecutorAdmissions,ExecutorMapping
from services.agent_coordinator.installed_admission import Requirement,StoredQualifications,CurrentPolicy

@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class ExecutorAdmissionTests(PostgresFixture,unittest.TestCase):
    migrations=(*scoped_fixture.ScopedDispatcherTests.migrations,
        'core/minimoi_actions/sql/001_runtime_bindings.sql','core/minimoi_actions/sql/009_observed_qualification.sql',
        'minimoi_portal/guild_ui/sql/007_mc_turn_ledger.sql','core/mc_domain_actions/sql/001_guest_action_evidence.sql',
        'core/mc_domain_actions/sql/002_guest_proposals.sql',
        *('core/mc_tools/sql/'+name+'.sql' for name in ('001_tool_turns','002_tool_run_binding','003_offer_display_and_clocks',
            '004_tool_turn_revocation','005_tool_runtime_instance','006_tool_policy')),
        'core/mc_delegation_dispatcher/sql/005_dispatcher_cutover.sql')
    tearDown=scoped_fixture.ScopedDispatcherTests.tearDown
    sql=scoped_fixture.ScopedDispatcherTests.sql
    request=scoped_fixture.ScopedDispatcherTests.request
    send=scoped_fixture.ScopedDispatcherTests.send
    def private(self,name,data):
        path=self.secure/name;path.write_text(json.dumps(data));path.chmod(0o600);return str(path)
    def setUp(self):
        scoped_fixture.ScopedDispatcherTests.setUp(self)
        self.secure=self.tmp.resolve()/'executor';self.secure.mkdir(mode=0o700)
        doc=json.loads(Path('services/mc_operations/policy/mc-policy.example.json').read_text())
        auth=dict(schema=policy_module.AUTHORITY_SCHEMA,revision=doc['revision'],digest=policy_module.digest_of(doc),
            approved_by='synthetic-owner',approved_at='2026-12-04T00:00:00Z',ref='synthetic-policy-approval')
        self.policy=CurrentPolicy(self.private('policy.json',doc),self.private('authority.json',auth),'dev')
        version=policy_module.compile_policy(json.dumps(doc).encode(),json.dumps(auth).encode()).version
        self.sql("INSERT INTO guild.mc_tool_policy(environment,policy_version) VALUES('dev',%s) ON CONFLICT(environment) DO UPDATE SET policy_version=excluded.policy_version",(version,))
        task=self.svc.get('task',self.tid,'tok-principal');unique=uuid4().hex
        self.who=Subject('principal',self.tid,'executor','runtime-'+unique,'instance-'+unique,self.seat,
            'session-'+unique,'run-'+unique,'dispatch-'+unique,1,'observation-'+unique,assignment_ref(task,'holder',self.seat),version,'synthetic','synthetic-domain')
        self.expires=datetime.now(timezone.utc)+timedelta(minutes=4)
        context=ActionContext('principal',self.seat,'dev','conversation-1','executor-issue',self.who.dispatch_id,1,self.expires,
            version,'role','recorded','zero',work_id='work-1')
        bindings=BindingStore(self.connect);registered=bindings.admit(context,self.who.runtime_call('dev').identity,self.who.session_key)
        bindings.bind(registered.context_reference,self.who.runtime_call('dev'));self.binding=registered.context_reference
        descriptor={k:v for k,v in asdict(self.who).items() if k not in ('principal','task_id','role','actor_id','assignment_ref','policy_version')}
        descriptor['binding_reference']=self.binding
        descriptor_path=self.private('descriptor.json',descriptor)
        self.requirement=Requirement('proposal-1','execute','synthetic-executor-only','1'*64,'2'*64,'3'*64)
        self.qualified=StoredQualifications((self.requirement,))
        with self.connect() as conn:
            QualificationStore().record(conn,self.pin,self.who,profile=self.requirement.profile,runtime_digest=self.requirement.runtime_digest,
                observer='independent-fixture-observer',evidence_ref='synthetic-fixture-evidence-'+unique,evidence=b'Local synthetic trial only; no provider qualification',
                observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=self.expires)
        self.hosts={'host-a':'a'*64,'host-b':'b'*64}
        self.mapping=ExecutorMapping(self.tid,'host-a','holder',self.seat,'proposal-1','conversation-1','work-1',version,
            descriptor_path,str(self.secure/'credential.json'))
        self.executor=self.make()
    def make(self,mapping=None,**changes):
        args=dict(pin=self.pin,principal='principal',data_scope='personal',hosts=self.hosts,mappings=(mapping or self.mapping,),policy=self.policy,qualified=self.qualified)
        args.update(changes);return ExecutorAdmissions(self.svc,**args)
    def issue(self,executor=None,**changes):
        executor=executor or self.executor
        with executor.scope.guard(),self.connect() as conn:
            issued,data=executor.issue(conn,self.tid,expires_at=changes.get('expires_at',self.expires))
        self.private('credential.json',data);return issued,data
    def resolve(self,executor=None,runner='host-a:runner'):
        executor=executor or self.executor
        with executor.scope.guard(),self.connect() as conn:
            task,_=executor.scope.task(self.tid)
            return executor.resolve(conn,task,runner)
    def test_explicit_issue_and_real_resolve(self):
        issued,_=self.issue();resolved=self.resolve()
        self.assertEqual(resolved.token,issued.token);self.assertEqual(resolved.seat,self.seat)
        self.assertNotIn(issued.token,repr(resolved))
        self.assertEqual(self.resolve(runner=None),resolved)
    def test_no_automatic_issue_or_qualification(self):
        with self.assertRaises(ValueError):self.resolve()
        self.sql('DELETE FROM guild.mc_observed_qualifications WHERE qualification_ref=%s',(self.who.qualification_ref,))
        with self.assertRaisesRegex(ValueError,'qualification'):self.issue()
    def test_wrong_host_and_changed_host_inventory(self):
        self.issue()
        with self.assertRaisesRegex(ValueError,'runner_mismatch'):self.resolve(runner='host-b:runner')
        self.hosts['host-a']='c'*64
        with self.assertRaisesRegex(ValueError,'host_changed'):self.resolve()
    def test_binding_scope_and_qualification_expiry_bound_issuance(self):
        with self.assertRaisesRegex(ValueError,'context_mismatch'):self.issue(self.make(replace(self.mapping,conversation='foreign')))
        with self.assertRaisesRegex(ValueError,'expiry_invalid'):self.issue(expires_at=self.expires+timedelta(seconds=1))
    def test_stopped_assignment_denies_issuance(self):
        scoped_fixture.ScopedDispatcherTests.stop(self)
        with self.assertRaisesRegex(ValueError,'scoped_control'):self.issue()
    def test_no_author_relabel(self):
        with self.connect() as conn:issued=EnrollmentStore().issue(conn,self.pin,replace(self.who,role='author'),expires_at=self.expires)
        _,data=self.issue();data['token']=issued.token;data['credential_id']=issued.credential_id;self.private('credential.json',data)
        with self.assertRaisesRegex(ValueError,'enrollment'):self.resolve()
    def test_expired_revoked_or_ambiguous_mapping_refuses(self):
        with self.assertRaisesRegex(ValueError,'ambiguous'):self.make(mappings=(self.mapping,self.mapping))
        issued,_=self.issue();self.resolve()
        with self.connect() as conn:EnrollmentStore().revoke(conn,self.pin,issued.credential_id)
        with self.assertRaisesRegex(ValueError,'enrollment'):self.resolve()
    def test_credential_file_permissions_and_rotation(self):
        _,data=self.issue();self.resolve();path=Path(self.mapping.credential_path);path.chmod(0o644)
        with self.assertRaises(ValueError):self.resolve()
        path.chmod(0o600);data['credential_id']=str(uuid4());self.private('credential.json',data)
        with self.assertRaisesRegex(ValueError,'credential_changed'):self.resolve()
    def test_symlink_and_duplicate_json_refuse(self):
        self.issue();path=Path(self.mapping.credential_path);target=path.with_name('kept.json');path.rename(target);path.symlink_to(target)
        with self.assertRaises(ValueError):self.resolve()
        path.unlink();path.write_text('{"token":"first","token":"second"}');path.chmod(0o600)
        with self.assertRaises(ValueError):self.resolve()
    def test_final_resolver_rechecks_real_policy_and_qualification(self):
        self.issue();scope=self.executor.scope
        store=DispatcherStore.enrolled(self.connect,scope_adapter=scope,principal='principal',environment='dev',authority=scoped_fixture.AUTH,grants=scoped_fixture.GRANTS)
        # Existing actual root approval bridge, selecting the configured executor.
        self.store=store;self.port.store=store;self.scope=scope
        scope.activate(self.connect);self.request();self.assertEqual(self.send(),'acknowledged')
        with self.assertRaisesRegex(ValueError,'qualification'):
            with store._tx() as cur:
                store._execution(cur,{'card_id':'C-root-1'},'host-a:runner')
                cur.execute("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()-interval '1 second' WHERE qualification_ref=%s",(self.who.qualification_ref,))
        with self.assertRaisesRegex(ValueError,'policy_changed'):
            with store._tx() as cur:
                store._execution(cur,{'card_id':'C-root-1'},'host-a:runner')
                cur.execute("UPDATE guild.mc_tool_policy SET policy_version=%s WHERE environment='dev'",('mc-policy:changed:'+'0'*64,))

    def test_private_install_is_durable_and_never_overwrites(self):
        cid=self.executor.issue_to_file(self.connect,self.tid,expires_at=self.expires)
        path=Path(self.mapping.credential_path);before=path.read_bytes()
        self.assertEqual(path.stat().st_mode & 0o777,0o600)
        self.assertEqual(json.loads(before)['credential_id'],cid)
        self.resolve()
        with self.assertRaises(FileExistsError):self.executor.issue_to_file(self.connect,self.tid,expires_at=self.expires)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(self.sql('SELECT count(*) AS n FROM guild.mc_runtime_enrollments WHERE runtime_id=%s',(self.who.runtime_id,))[0]['n'],1)

    def test_failed_final_install_removes_only_new_file_and_rolls_back(self):
        with patch.object(self.executor,'resolve',side_effect=ActionContractError('synthetic-final-refusal')):
            with self.assertRaisesRegex(ValueError,'synthetic-final-refusal'):
                self.executor.issue_to_file(self.connect,self.tid,expires_at=self.expires)
        self.assertFalse(Path(self.mapping.credential_path).exists())
        self.assertEqual(self.sql('SELECT count(*) AS n FROM guild.mc_runtime_enrollments WHERE runtime_id=%s',(self.who.runtime_id,))[0]['n'],0)

    def test_credential_changed_in_transaction_fails_before_new_locks(self):
        _,data=self.issue();scope=self.executor.scope
        with scope.guard(),self.connect() as conn:
            task,_=scope.task(self.tid);selected=self.executor.resolve(conn,task,'host-a:runner')
            data['credential_id']=str(uuid4());self.private('credential.json',data)
            with patch.object(EnrollmentStore,'authenticate_credential',side_effect=AssertionError('must reject before new locks')):
                with self.assertRaisesRegex(ValueError,'credential_changed'):self.executor.resolve(conn,task,selected.runner_id)

    def test_binding_expiration_is_rechecked_after_real_lock_wait(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading,time
        self.issue();scope=self.executor.scope
        store=DispatcherStore.enrolled(self.connect,scope_adapter=scope,principal='principal',environment='dev',authority=scoped_fixture.AUTH,grants=scoped_fixture.GRANTS)
        self.store=store;self.port.store=store;self.scope=scope
        scope.activate(self.connect);self.request();self.assertEqual(self.send(),'acknowledged')
        self.sql("UPDATE guild.mc_runtime_bindings SET expires_at=clock_timestamp()+interval '500 milliseconds',context=jsonb_set(context,'{expires_at}',to_jsonb((clock_timestamp()+interval '500 milliseconds')::text)) WHERE dispatch_id=%s",(self.who.dispatch_id,))
        blocker=self.connect();entered=threading.Event()
        with blocker.cursor() as cur:cur.execute('SELECT pg_advisory_xact_lock(739010)')
        def waiting():
            with store._tx() as cur:
                store._execution(cur,{'card_id':'C-root-1'},'host-a:runner');entered.set()
                cur.execute('SELECT pg_advisory_xact_lock(739010)')
                cur.execute("UPDATE guild.mc_delegations SET brief='must rollback'")
        try:
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(waiting);self.assertTrue(entered.wait(2));time.sleep(.65)
                self.assertFalse(future.done());blocker.rollback()
                with self.assertRaises((ValueError,RegistryUnavailable)):future.result(3)
        finally:blocker.close()
        self.assertEqual(self.sql("SELECT count(*) AS n FROM guild.mc_delegations WHERE brief='must rollback'")[0]['n'],0)

    def test_cleanup_keeps_original_error_if_file_already_removed(self):
        def missing(*args):
            Path(self.mapping.credential_path).unlink()
            raise ActionContractError('original-install-failure')
        with patch.object(self.executor,'resolve',side_effect=missing):
            with self.assertRaisesRegex(ValueError,'original-install-failure'):
                self.executor.issue_to_file(self.connect,self.tid,expires_at=self.expires)
        self.assertFalse(Path(self.mapping.credential_path).exists())

    def test_cleanup_never_unlinks_a_replacement_inode(self):
        def replaced(*args):
            path=Path(self.mapping.credential_path);path.rename(path.with_name('original-inode.json'))
            path.write_text('synthetic replacement');path.chmod(0o600)
            raise ActionContractError('original-install-failure')
        with patch.object(self.executor,'resolve',side_effect=replaced):
            with self.assertRaisesRegex(ValueError,'original-install-failure'):
                self.executor.issue_to_file(self.connect,self.tid,expires_at=self.expires)
        self.assertEqual(Path(self.mapping.credential_path).read_text(),'synthetic replacement')
