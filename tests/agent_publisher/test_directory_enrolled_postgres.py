"""Actual linked publisher pipeline; synthetic isolated runtime observations."""
import unittest
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import test_enrolled_postgres as base
from postgres_fixture_support import DSN,PostgresFixture
from test_agent_directory_postgres import cleanup_directory_fixture
from core.minimoi_actions.agent_directory import AgentDirectory,Card,InstalledRoute
from core.minimoi_actions.directory_admission import DirectoryAdmission
from core.minimoi_actions.binding_store import BindingStore
from core.minimoi_actions.context import ActionContext,ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore
from core.minimoi_actions.qualification import QualificationStore
from core.agent_publisher.enrolled import EnrolledAuthority,ROLES
from core.agent_publisher.retained import EvidenceBroker,JournalRepository
from core.agent_publisher import Publisher


@unittest.skipUnless(DSN,'requires disposable PostgreSQL')
class DirectoryPublisherTests(PostgresFixture,unittest.TestCase):
    migrations=base.EnrolledPipelineTests.migrations+('core/minimoi_actions/sql/001_runtime_bindings.sql',
        'core/minimoi_actions/sql/009_observed_qualification.sql','core/minimoi_actions/sql/011_agent_directory.sql',
        'core/minimoi_actions/sql/012_parent_session_links.sql')
    @classmethod
    def tearDownClass(cls):cleanup_directory_fixture(cls)

    def setUp(self):
        base.EnrolledPipelineTests.setUp(self)
        profile='synthetic-publisher';operation='fixture.inspect';operations=(operation,self.pub.request.operation)
        self.directory=AgentDirectory((InstalledRoute('synthetic-transport',profile,('task',),operations,tuple(('task',op) for op in operations)),))
        self.store=EnrollmentStore(directory=self.directory,pin=self.pin)
        self.routes={};self.parents={};seats=set()
        for role in ROLES:
            old=self.subjects[role];suffix=uuid4().hex
            who=replace(old,runtime_id='linked-'+suffix,instance_id='boot-'+suffix,session_key='session-'+suffix,
                dispatch_id='dispatch-'+suffix,qualification_ref='qualification-'+suffix)
            until=datetime.now(timezone.utc)+timedelta(minutes=5)
            observation=role=='verifier';mode='reconcile' if observation else 'execute'
            with self.db() as conn:
                if who.actor_id not in seats:
                    self.directory.put_card(conn,self.pin,who.principal,who.actor_id,
                        Card('Synthetic publisher participant','synthetic','managed_session','synthetic-transport',profile,
                            'fixture-host',('task',),operations,('personal',)),request_id=str(uuid4()),expected_version=0)
                    seats.add(who.actor_id)
                parent=self.directory.enroll(conn,self.pin,who.principal,who.actor_id,1,session_id=str(uuid4()),
                    runtime_id=who.runtime_id,instance_id=who.instance_id,session_key=who.session_key,
                    host_reference='fixture-host',expires_at=until,observation_only=observation)
            binding=BindingStore(self.connect,directory=self.directory,pin=self.pin,principal=who.principal,
                parent_session_id=parent.identity.enrollment_session_id,work_kind='task',observation_only=observation)
            context=ActionContext(who.principal,who.actor_id,'dev','publication-conversation','publication-turn',who.dispatch_id,
                1,until,who.policy_version,'role','recorded','zero',work_id=who.task_id)
            ref=binding.admit(context,who.runtime_call('dev').identity,who.session_key).context_reference
            binding.bind(ref,who.runtime_call('dev'))
            with self.db() as conn:
                issued=self.store.issue(conn,self.pin,who,expires_at=until,
                    parent_session_id=parent.identity.enrollment_session_id,observation_only=observation)
                QualificationStore().record(conn,self.pin,who,profile=profile,runtime_digest='a'*64,
                    observer='independent-fixture',evidence_ref='fixture-'+suffix,evidence=b'Synthetic local isolation only',
                    observed_at=datetime.now(timezone.utc)-timedelta(seconds=1),expires_at=until,observation_only=observation)
            self.tokens[role]=issued.token;self.issued[role]=issued;self.subjects[role]=who
            self.parents[role]=parent;self.qualification_refs.add(who.qualification_ref)
            self.routes[(who.principal,who.task_id,role,mode)]=DirectoryAdmission(who.principal,who.task_id,who.role,mode,
                parent.identity.enrollment_session_id,'task',self.pub.request.operation if role in ('publisher','verifier') else operation,profile,'synthetic-transport','fixture-host',ref,
                'publication-conversation',who.task_id)
        self.adapter=EnrolledAuthority(self.connect,pin=self.pin,journal=self.journal,retained=self.kept,
            data_scope='personal',policy=lambda conn,pub,mode:self.policy,
            qualified=lambda conn,pin,subject,mode:self.qualification_allowed and subject.qualification_ref in self.qualification_refs,
            credentials=lambda mode:self.tokens['publisher' if mode=='execute' else 'verifier'],
            directory=self.directory,directory_routes=self.routes)
        self.broker=EvidenceBroker(self.kept,self.adapter.resolve,self.checks)
        self.repo=JournalRepository(self.kept,self.journal,self.grants,data_scope='personal',authenticate=self.adapter.authenticate)
        self.fresh_evidence(adopt=True)
        self.service=Publisher(self.connect,self.repo,self.target,worker_id='linked-fixture')

    def test_linked_pipeline_publishes_and_historical_original_survives(self):
        result=self.publish();self.assertEqual(result['state'],'verified')
        self.assertEqual(self.head().strip().decode(),self.pub.result_revision)

    def test_parent_revocation_blocks_evidence_and_publish(self):
        with self.db() as conn:self.directory.revoke(conn,self.pin,self.pub.principal_id,self.parents['author'].identity.enrollment_session_id)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.adapter.resolve(self.tokens['author'],'author',self.pub)
        self.assert_denied('session_unavailable')

    def test_earlier_parent_expiry_during_later_review_wait_blocks_publish(self):
        import time
        from unittest.mock import patch
        with self.db() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_sessions SET enrollment_expires_at=clock_timestamp()+interval '1 second' WHERE enrollment_session_id=%s",
                (self.parents['author'].identity.enrollment_session_id,))
        original=self.adapter._retained_snapshot
        def later(conn,pub,who,role,policy):
            result=original(conn,pub,who,role,policy)
            if role=='review':time.sleep(1.1)
            return result
        with patch.object(self.adapter,'_retained_snapshot',later):
            self.assert_denied('participant_authority_expired')

    def test_participant_snapshot_no_secrets_and_missing_map_refused(self):
        with self.adapter.transaction() as conn:
            policy=self.adapter._policy(conn,self.pub,'execute')
            check=self.adapter.token_snapshot(conn,self.pub,self.tokens['author'],'author',policy,'execute')
            self.assertEqual(check.enrollment.parent,self.parents['author'].identity)
            self.assertGreater(check.binding_expires_at,check.checked_at)
            self.assertGreater(check.qualification_expires_at,check.checked_at)
            self.assertNotIn(self.tokens['author'],repr(check))
        del self.adapter.directory_routes[(self.pub.principal_id,self.pub.task_id,'author','execute')]
        self.assert_denied('directory_mapping_missing')

    def raw_records(self,records):
        from services.partnership_tasks.journal import Plan,Write
        from core.canonical_json import digest
        result=self.journal.run(str(uuid4()),digest(records),lambda:Plan(
            [Write(path,record) for path,record in records],None,'synthetic-barrier-records'))
        self.assertEqual(result['outcome'],'accepted')

    def test_own_pending_barrier_blocks_publish_but_not_verifier_observation(self):
        barrier=dict(operation_id='OB-qresume-'+'a'*40,prepare_receipt_digest='sha256:'+'b'*64)
        self.write_task(dict(self.task,pending_question_resume=barrier))
        self.assert_denied('question_resume_pending')
        with self.adapter.transaction() as conn:
            self.assertEqual(self.adapter.authenticate(conn,self.pub,'reconcile'),self.policy.version)

    def test_ancestor_pending_barrier_and_broken_ancestry_refuse(self):
        from copy import deepcopy
        parent_id='TK-parent-fixture';child=deepcopy(self.task);child['parent_ref']=parent_id
        parent=deepcopy(self.task);parent['task_id']=parent_id;parent['parent_ref']=None
        parent['pending_question_resume']=dict(operation_id='OB-qresume-'+'a'*40,prepare_receipt_digest='sha256:'+'b'*64)
        self.raw_records([('tasks/'+self.pub.task_id+'.json',child),('tasks/'+parent_id+'.json',parent)])
        with self.adapter.transaction() as conn,self.assertRaisesRegex(ActionContractError,'question_resume_pending'):
            self.adapter._controls(conn,self.pub)
        for changes in ({'task_id':'TK-impostor-fixture'},{'data_scope':'shared:other'},{'environment':'prod'},
                        {'parent_ref':'TK-absent-fixture'},{'parent_ref':self.pub.task_id}):
            with self.subTest(changes=changes):
                bad=dict(parent,**changes)
                self.raw_records([('tasks/'+parent_id+'.json',bad)])
                with self.adapter.transaction() as conn,self.assertRaisesRegex(ActionContractError,'question_ancestry_invalid'):
                    self.adapter._controls(conn,self.pub)

for name in ('db','row','publish','reconcile','expire','revoke','write_task','head','capture_evidence','authenticate',
             'enroll','fresh_evidence','assert_denied'):
    setattr(DirectoryPublisherTests,name,getattr(base.EnrolledPipelineTests,name))
