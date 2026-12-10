"""Directory-linked executor composition, synthetic evidence only."""
from dataclasses import asdict,replace
from types import MappingProxyType
from uuid import uuid4
import test_executor_admission_postgres as base
from test_agent_directory_postgres import cleanup_directory_fixture
from core.minimoi_actions.agent_directory import AgentDirectory,Card,InstalledRoute
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.context import ActionContext,ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore
from core.minimoi_actions.qualification import QualificationStore
from services.agent_coordinator.installed_admission import StoredQualifications
from core.mc_delegation_dispatcher.scoped_execution import JournalDispatcherScope
from datetime import datetime,timedelta,timezone


class DirectoryExecutorTests(base.ExecutorAdmissionTests):
    operation='delegate.start_research'
    profile_override=None
    migrations=base.ExecutorAdmissionTests.migrations[:-1]+(
        'core/minimoi_actions/sql/011_agent_directory.sql','core/minimoi_actions/sql/012_parent_session_links.sql',
        base.ExecutorAdmissionTests.migrations[-1])

    @classmethod
    def tearDownClass(cls):
        # This class installs/recreates the dispatcher cutover fixture too.
        # Remove its marker before later coordinator fixtures truncate epochs.
        with cls.guard.cursor() as cur:cur.execute('DROP TABLE IF EXISTS guild.mc_dispatcher_cutovers')
        cls.guard.commit()
        cleanup_directory_fixture(cls)

    def make(self,mapping=None,**changes):
        if getattr(self,'directory',None) is not None:changes.setdefault('directory',self.directory)
        return super().make(mapping,**changes)

    def setUp(self):
        self.directory=None
        super().setUp()
        operation=self.operation
        if self.profile_override is not None:
            self.requirement=replace(self.requirement,profile=self.profile_override)
            self.qualified=StoredQualifications((self.requirement,))
        card=Card('Synthetic managed worker','synthetic','bounded_job','synthetic-transport',
            self.requirement.profile,'host-a',('task',),(operation,),('personal',))
        self.directory=AgentDirectory((InstalledRoute(card.transport_ref,card.profile_ref,('task',),(operation,),(('task',operation),)),))
        self.who=replace(self.who,runtime_id='parent-'+uuid4().hex,instance_id='boot-'+uuid4().hex,
            session_key='session-'+uuid4().hex,dispatch_id='dispatch-'+uuid4().hex,qualification_ref='qual-'+uuid4().hex)
        with self.connect() as c:
            self.directory.put_card(c,self.pin,'principal',self.seat,card,request_id=str(uuid4()),expected_version=0)
            self.parent=self.directory.enroll(c,self.pin,'principal',self.seat,1,session_id=str(uuid4()),
                runtime_id=self.who.runtime_id,instance_id=self.who.instance_id,session_key=self.who.session_key,
                host_reference='host-a',expires_at=self.expires)
        bindings=BindingStore(self.connect,directory=self.directory,pin=self.pin,principal='principal',
            parent_session_id=self.parent.identity.enrollment_session_id,work_kind='task')
        context=ActionContext('principal',self.seat,'dev','conversation-1','executor-issue',self.who.dispatch_id,1,self.expires,
            self.who.policy_version,'role','recorded','zero',work_id='work-1')
        registered=bindings.admit(context,self.who.runtime_call('dev').identity,self.who.session_key)
        bindings.bind(registered.context_reference,self.who.runtime_call('dev'));self.binding=registered.context_reference
        descriptor={k:v for k,v in asdict(self.who).items() if k not in ('principal','task_id','role','actor_id','assignment_ref','policy_version')}
        descriptor['binding_reference']=self.binding;self.private('descriptor.json',descriptor)
        with self.connect() as c:
            QualificationStore().record(c,self.pin,self.who,profile=self.requirement.profile,runtime_digest=self.requirement.runtime_digest,
                observer='independent-fixture-observer',evidence_ref='fixture-'+uuid4().hex,evidence=b'Synthetic local qualification only',
                observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=self.expires)
        self.mapping=replace(self.mapping,parent_session_id=self.parent.identity.enrollment_session_id,
            work_kind='task',operation=operation)
        self.executor=self.make()

    def snapshot(self,operation=None):
        operation=operation or self.operation
        with self.executor.scope.guard(),self.connect() as c:
            task,_=self.executor.scope.task(self.tid)
            return self.executor.checked_snapshot(c,task,'host-a:runner',work_kind='task',operation=operation)

    def test_exact_snapshot_and_operation(self):
        issued,_=self.issue();snapshot=self.snapshot()
        self.assertEqual(snapshot.parent,self.parent.identity)
        self.assertEqual(snapshot.credential_id,issued.credential_id)
        self.assertEqual(snapshot.subject,self.who)
        self.assertEqual(snapshot.requirement,self.requirement)
        with self.assertRaises(TypeError):snapshot.card_resolution['profile_ref']='different'
        self.assertEqual(snapshot.card_resolution['operation'],self.operation)
        self.assertEqual(snapshot.card_resolution['host_ref'],'host-a')
        self.assertLess(snapshot.checked_at,snapshot.expires_at)
        self.assertLessEqual(snapshot.expires_at,self.expires)
        self.assertNotIn(issued.token,repr(snapshot))
        with self.assertRaisesRegex(ValueError,'directory_operation'):self.snapshot('delegate.card')

    def test_parent_revocation_and_card_replacement_refuse(self):
        self.issue()
        with self.connect() as c:self.directory.revoke(c,self.pin,'principal',self.parent.identity.enrollment_session_id)
        with self.assertRaisesRegex(ValueError,'session_unavailable'):self.resolve()

    def test_wrong_injected_enrollment_pin_refuses(self):
        with self.assertRaisesRegex(ValueError,'enrollment_configuration'):
            JournalDispatcherScope(self.svc,pin=self.pin,principal='principal',data_scope='personal',
                worker_resolver=self.executor.resolve,enrollments=EnrollmentStore())

    def test_exact_card_host_required_before_issuance(self):
        with self.assertRaisesRegex(ValueError,'directory_route'):
            self.issue(self.make(replace(self.mapping,host_id='host-b')))

    def test_card_revision_change_refuses_existing_executor(self):
        self.issue()
        with self.connect() as c:
            old=self.directory.read_card(c,self.pin,'principal',self.seat,1,read_scopes=('personal',))['card']
            for name in ('work_kinds','operations','scopes'):old[name]=tuple(old[name])
            self.directory.put_card(c,self.pin,'principal',self.seat,replace(Card(**old),label='Changed'),
                request_id=str(uuid4()),expected_version=1)
        with self.assertRaisesRegex(ValueError,'session_unavailable'):self.resolve()


class DirectoryBuildExecutorTests(DirectoryExecutorTests):
    # Synthetic independent observation only, never a real provider qualification.
    operation='delegate.start_build'
    profile_override='synthetic-build-executor'

    def test_build_cannot_select_research_or_unregistered_pair(self):
        self.issue()
        with self.assertRaisesRegex(ValueError,'directory_operation'):
            self.snapshot('delegate.start_research')
        with self.assertRaisesRegex(ValueError,'operation_unsupported'):
            self.issue(self.make(replace(self.mapping,operation='delegate.start_research')))
        with self.assertRaisesRegex(ValueError,'directory_mapping'):
            self.make(replace(self.mapping,operation='delegate.anything'))

    def test_recorded_qualification_profile_must_match_current_card(self):
        self.issue()
        self.sql('UPDATE guild.mc_observed_qualifications SET profile=%s WHERE qualification_ref=%s',
            ('synthetic-wrong-profile',self.who.qualification_ref))
        with self.assertRaisesRegex(ValueError,'qualification'):self.resolve()

    def test_installed_requirement_cannot_substitute_directory_profile(self):
        other=StoredQualifications((replace(self.requirement,profile='synthetic-other-profile'),))
        with self.assertRaisesRegex(ValueError,'directory_route'):
            self.issue(self.make(qualified=other))
