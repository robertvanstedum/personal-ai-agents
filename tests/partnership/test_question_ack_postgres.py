"""Real PG writer authority and Journal conflict tests; synthetic ACK states only."""
import importlib.util
from pathlib import Path
import sys
import unittest
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4
from copy import deepcopy
from core.canonical_json import digest
from services.partnership_tasks.question_ack import AckWriter,writer_context,validate_writer
from services.partnership_tasks.journal import Plan,Write,Refused
from tests.partnership import test_owner_questions_postgres as question_fixture
from tests.partnership.test_root_admission_postgres import DSN,PostgresFixture
from tests.partnership.test_journal import evidence

# Read-only exact dependency snapshot until integrated root supplies the module.
try:from core.minimoi_actions.agent_directory import AgentDirectory,Card,InstalledRoute
except ModuleNotFoundError:
    source=Path(__file__).parents[2]/'_working/segment16/dependencies/agent_directory.py'
    spec=importlib.util.spec_from_file_location('core.minimoi_actions.agent_directory',source)
    module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    from core.minimoi_actions.agent_directory import AgentDirectory,Card,InstalledRoute

def cleanup_directory_fixture(cls):
    """Drop only this fixture's additive directory/link schema after its class.

    Product migration stays strict. Existing binding/enrollment/installation tables
    remain, so mixed suites can recreate this owned additive schema independently.
    """
    try:
        with cls.guard.cursor() as cur:
            for table in ('mc_runtime_bindings','mc_runtime_enrollments'):
                cur.execute('SELECT to_regclass(%s)',('guild.'+table,))
                if cur.fetchone()[0] is not None:
                    cur.execute('ALTER TABLE guild.'+table+' DROP COLUMN IF EXISTS parent_enrollment_session_id CASCADE')
            cur.execute('ALTER TABLE guild.mc_runtime_bindings DROP COLUMN IF EXISTS work_kind CASCADE')
            cur.execute('ALTER TABLE guild.mc_runtime_bindings DROP COLUMN IF EXISTS observation_only CASCADE')
            cur.execute('DROP FUNCTION IF EXISTS guild.mc_parent_link_immutable() CASCADE')
            cur.execute('DROP FUNCTION IF EXISTS guild.mc_parent_session_immutable() CASCADE')
            cur.execute('DROP FUNCTION IF EXISTS guild.mc_agent_directory_immutable() CASCADE')
            for column in ('enrollment_session_id','installation','restore_epoch','seat_id','card_revision',
                           'instance_id','host_reference','enrollment_token_sha256','enrolled_at',
                           'enrollment_expires_at','enrollment_revoked_at','enrollment_observation_only'):
                cur.execute('ALTER TABLE guild.mc_runtime_sessions DROP COLUMN IF EXISTS '+column+' CASCADE')
            cur.execute('DROP TABLE IF EXISTS guild.mc_agent_directory_requests,guild.mc_agent_directory_cutovers,guild.mc_agent_seat_cards,guild.mc_agent_seats CASCADE')
        cls.guard.commit()
    finally:cls.guard.close()


@unittest.skipUnless(DSN,'requires disposable PostgreSQL')
class AckAuthorityTests(PostgresFixture,unittest.TestCase):
    migrations=('core/minimoi_actions/sql/001_runtime_bindings.sql',*question_fixture.OwnerQuestionTests.migrations,('core/minimoi_actions/sql/011_agent_directory.sql' if (Path(__file__).parents[2]/'core/minimoi_actions/sql/011_agent_directory.sql').exists() else '_working/segment16/dependencies/011_agent_directory.sql'))
    @classmethod
    def tearDownClass(cls):cleanup_directory_fixture(cls)

    setUpBase=question_fixture.OwnerQuestionTests.setUpBase
    setUp=question_fixture.OwnerQuestionTests.setUp
    canonical=question_fixture.OwnerQuestionTests.canonical
    task=question_fixture.OwnerQuestionTests.task
    question=question_fixture.OwnerQuestionTests.question
    open=question_fixture.OwnerQuestionTests.open
    body=question_fixture.OwnerQuestionTests.body
    post=question_fixture.OwnerQuestionTests.post
    answer=question_fixture.OwnerQuestionTests.answer

    def ready(self):
        self.open();self.answer();r=self.post('resume',self.body('resume'));return r.json['operation_id']

    def synthetic_ack(self,op):
        """Seed only to test later input, never counted as SQL prepare/ACK proof."""
        q=self.question();t=self.task();ack=dict(schema='minimoi.question_resume_ack/1',operation_id=op,question_id=self.qid,
            task_id=self.tid,prepare_receipt_digest='sha256:'+'a'*64,target_revision=t['revision']+1,target_fence=t['fence_generation']+1)
        t=dict(t,state='submitted',waiting=None,revision=ack['target_revision'],fence_generation=ack['target_fence'],active_question_ref=None,
               pending_question_resume=dict(operation_id=op,prepare_receipt_digest=ack['prepare_receipt_digest']))
        q=dict(q,state='resumed',resume_ack=ack,revision=q['revision']+1)
        docs=[('tasks/'+self.tid+'.json',t),('questions/'+self.qid+'.json',q)]
        result=self.svc.journal.run('cmd-synthetic-ack',digest(docs),lambda:Plan([Write(*d) for d in docs],t['revision'],'task.question_ack',evidence([p for p,_ in docs])))
        self.assertEqual(result['outcome'],'accepted')

    def test_pre_ack_view_conflicting_answer_invalidates_activation(self):
        op=self.ready();body=self.body(text='Different owner choice');self.synthetic_ack(op)
        r=self.post('answer',body);self.assertEqual(r.json['disposition'],'conflicting')
        self.assertEqual(self.question()['state'],'conflicted');self.assertIsNotNone(self.task()['pending_question_resume'])

    def test_post_ack_duplicate_does_not_remove_barrier(self):
        op=self.ready();self.synthetic_ack(op)
        r=self.post('answer',self.body(text='Owner chooses A'));self.assertEqual(r.json['disposition'],'duplicate_content')
        self.assertEqual(self.question()['state'],'resumed');self.assertIsNotNone(self.task()['pending_question_resume'])

    def writer(self,op):
        from services.partnership_tasks.auth import token_sha256
        token='tok-platform';old=self.svc.bindings._by_hash[token_sha256(token)]
        b=replace(old,operations=old.operations|{'task.question_ack'})
        self.svc.bindings._by_hash[token_sha256(token)]=b
        route=InstalledRoute('local','ack',('task',),('task.question_ack',),(('task','task.question_ack'),))
        directory=AgentDirectory((route,));card=Card('ACK writer','platform','managed_session','local','ack','host-ack',('task',),('task.question_ack',),('personal',))
        runtime='ack-'+uuid4().hex;session_key='session-'+uuid4().hex
        with self.connect() as conn:
            directory.put_card(conn,self.pin,'principal',b.seat,card,request_id=str(uuid4()),expected_version=0)
            with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
            issued=directory.enroll(conn,self.pin,'principal',b.seat,1,session_id=str(uuid4()),runtime_id=runtime,instance_id='instance',session_key=session_key,host_reference='host-ack',expires_at=now+timedelta(minutes=2))
        self.questions._ack_writer=AckWriter(directory,token,b.binding_id,issued.identity.enrollment_session_id,issued.token,b.seat,1,runtime,'instance',session_key)
        return issued

    def test_actual_directory_writer_and_expiry_snapshot(self):
        op=self.ready();issued=self.writer(op)
        def checked():
            with self.connect() as conn:
                with writer_context(self.questions,conn,op):
                    self.assertEqual(validate_writer(self.questions,op).seat,issued.identity.seat_id)
                with self.assertRaisesRegex(Refused,'not_locked'):validate_writer(self.questions,op)
        self.svc.journal.view(checked)

    def test_revoked_actual_directory_writer_refused(self):
        op=self.ready();issued=self.writer(op)
        with self.connect() as conn:self.questions._ack_writer.directory.revoke(conn,self.pin,'principal',issued.identity.enrollment_session_id)
        def checked():
            with self.connect() as conn:
                with self.assertRaisesRegex(ValueError,'agent_session_unavailable'):
                    with writer_context(self.questions,conn,op):pass
        self.svc.journal.view(checked)

    def test_session_expires_during_later_wait_final_snapshot_refuses(self):
        op=self.ready();issued=self.writer(op)
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_sessions SET enrollment_expires_at=clock_timestamp()+interval '0.5 second' WHERE enrollment_session_id=%s",(issued.identity.enrollment_session_id,))
        def checked():
            with self.connect() as conn:
                with writer_context(self.questions,conn,op):
                    with conn.cursor() as cur:cur.execute('SELECT pg_sleep(0.6)')
                    with self.assertRaisesRegex(Refused,'writer_expired'):validate_writer(self.questions,op)
        self.svc.journal.view(checked)

    def test_local_writer_revocation_during_later_wait_refuses(self):
        from services.partnership_tasks.auth import token_sha256
        op=self.ready();self.writer(op)
        def checked():
            with self.connect() as conn:
                with writer_context(self.questions,conn,op):
                    key=token_sha256('tok-platform');b=self.svc.bindings._by_hash[key]
                    self.svc.bindings._by_hash[key]=replace(b,revoked_at=self.svc._clock())
                    with self.assertRaisesRegex(Refused,'writer_refused'):validate_writer(self.questions,op)
        self.svc.journal.view(checked)
