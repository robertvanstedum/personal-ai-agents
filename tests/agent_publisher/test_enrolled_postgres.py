"""Real enrollment/journal/Git/receipt pipeline; qualification is synthetic only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import threading
import unittest
from uuid import uuid4

import psycopg2
import test_retained_postgres as retained_fixture
from postgres_fixture_support import DSN, PostgresFixture
from core.agent_publisher import Publisher
from core.agent_publisher.enrolled import EnrolledAuthority, Policy, assignment, ROLES
from core.agent_publisher.retained import EvidenceBroker, JournalRepository, Retained
from core.minimoi_actions.context import ActionContractError
from core.workshop_journal.errors import SourceRefused
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.installation import EpochPin


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class EnrolledPipelineTests(PostgresFixture, unittest.TestCase):
    migrations = retained_fixture.RetainedPipelineTests.migrations + (
        'core/minimoi_actions/sql/007_installation_authority.sql',
        'core/minimoi_actions/sql/008_runtime_enrollment.sql',
        'core/minimoi_actions/sql/010_scoped_controls.sql')
    db = retained_fixture.RetainedPipelineTests.db
    row = retained_fixture.RetainedPipelineTests.row
    publish = retained_fixture.RetainedPipelineTests.publish
    reconcile = retained_fixture.RetainedPipelineTests.reconcile
    expire = retained_fixture.RetainedPipelineTests.expire
    revoke = retained_fixture.RetainedPipelineTests.revoke
    head = retained_fixture.RetainedPipelineTests.head
    capture_evidence = retained_fixture.RetainedPipelineTests.capture_evidence
    authenticate = retained_fixture.RetainedPipelineTests.authenticate

    def write_task(self,record):
        if not hasattr(self,'canonical_template'):
            return retained_fixture.RetainedPipelineTests.write_task(self,record)
        from copy import deepcopy
        from core.agent_publisher.retained import encoded
        from services.partnership_tasks.journal import Plan,Write
        import hashlib
        full=deepcopy(self.canonical_template);full.update(record)
        full.update(task_id=self.pub.task_id,data_scope='personal')
        for artifact_set in full.get('artifact_sets',[]):
            for artifact in artifact_set.get('artifacts',[]):
                artifact.setdefault('store','artifacts');artifact.setdefault('id','publisher-result');artifact.setdefault('edition','1')
            artifact_set.setdefault('digest','sha256:'+hashlib.sha256(encoded(artifact_set.get('artifacts',[]))).hexdigest())
            artifact_set.setdefault('submitted_by','author');artifact_set.setdefault('task_revision',full['revision'])
            artifact_set.setdefault('interpretation_ref',full['interpretation_ref'])
        if record is self.task:self.task=full
        result=self.journal.run(str(uuid4()),hashlib.sha256(encoded(full)).hexdigest(),
            lambda:Plan([Write('tasks/'+self.pub.task_id+'.json',full)],full['revision'],'synthetic-canonical-task'))
        self.assertEqual(result['outcome'],'accepted')

    def setUp(self):
        retained_fixture.RetainedPipelineTests.setUp(self)
        from tests.partnership.synth import service,Flow
        template_service=service(self.journal.root.parent/'canonical-template')
        tid=Flow(template_service).promoted_task()
        self.canonical_template=template_service.get('task',tid,'tok-principal')
        self.pub=replace(self.pub,task_id=tid)
        self.context=replace(self.context,work_id=tid)
        self.grant=replace(self.grant,work_id=tid)
        raw=self.kept.get(self.pub.artifact_sha256)
        self.kept=Retained(self.kept.root.parent/'enrolled-kept')
        self.kept.put(raw)
        self.target.kept=self.kept
        self.store=EnrollmentStore()
        self.pin=EpochPin('synthetic-install-'+uuid4().hex,'dev',str(uuid4()))
        self.pub=replace(self.pub,installation_id=self.pin.installation,restore_epoch=self.pin.epoch)
        self.task.update(holder='author',lead='publisher',parent_ref=None,assignments=[
            dict(role=role,seat=seat,from_revision=1,to_revision=None,command_id='trusted-assignment',
                 effective_from_at='2026-12-03T00:00:00Z',effective_to_at=None,reason='synthetic fixture')
            for role,seat in [('holder','author'),('verifier','reviewer'),('lead','publisher')]])
        self.write_task(self.task)
        self.policy=Policy('policy-1',('unit',),True,True)
        self.qualification_allowed=True
        self.tokens={};self.subjects={};self.issued={};self.qualification_refs=set()
        with self.db() as conn:
            self.store.installations.initialize(conn,self.pin)
            self.store.installations.activate(conn,self.pin)
            for role in ROLES:
                actor,reference=assignment(self.journal,self.pub,role,'personal',executing=True)
                subject=Subject(self.pub.principal_id,self.pub.task_id,ROLES[role][0],
                    'runtime-'+role,'boot-'+role,actor,'session-'+role,'run-'+role,'dispatch-'+role,1,
                    'qualification-'+role,reference,self.policy.version,'family-'+role,'domain-'+role)
                self.enroll(conn,role,subject)
        self.adapter=EnrolledAuthority(self.connect,pin=self.pin,journal=self.journal,retained=self.kept,
            data_scope='personal',policy=lambda conn,pub,mode:self.policy,
            qualified=lambda conn,pin,subject,mode:self.qualification_allowed and subject.qualification_ref in self.qualification_refs,
            credentials=lambda mode:self.tokens['publisher' if mode=='execute' else 'verifier'])
        self.broker=EvidenceBroker(self.kept,self.adapter.resolve,self.checks)
        self.repo=JournalRepository(self.kept,self.journal,self.grants,data_scope='personal',authenticate=self.adapter.authenticate)
        self.fresh_evidence()
        self.service=Publisher(self.connect,self.repo,self.target,worker_id='enrolled-fixture')

    def enroll(self,conn,role,subject,pin=None,observation_only=False):
        issued=self.store.issue(conn,pin or self.pin,subject,expires_at=datetime.now(timezone.utc)+timedelta(minutes=10),
                                observation_only=observation_only)
        self.tokens[role]=issued.token;self.subjects[role]=subject;self.issued[role]=issued
        self.qualification_refs.add(subject.qualification_ref)
        return issued

    def fresh_evidence(self, *, adopt=False):
        self.pub=replace(self.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()))
        if adopt:
            self.broker.deliver(self.tokens['author'],'author',self.pub)
            self.broker.adopt(self.tokens['author'],self.pub,report=b'Current author inspected and adopts exact retained bytes.')
        else:
            self.broker.submit(self.tokens['author'],self.pub,self.kept.get(self.pub.artifact_sha256))
        self.broker.deliver(self.tokens['test'],'test',self.pub)
        self.broker.tests(self.tokens['test'],self.pub)
        self.broker.deliver(self.tokens['review'],'review',self.pub)
        self.broker.review(self.tokens['review'],self.pub,verdict='approved',blocking_findings=(),report=b'Synthetic independently inspected artifact.')
        self.evidence=self.broker.seal(self.pub,author_token=self.tokens['author'],review_tokens=(self.tokens['review'],))
        self.intent=replace(self.intent,operation_id=self.pub.operation_id,request=self.pub.request)
        self.grant=replace(self.grant,argument_digests=(self.pub.request.arguments_sha256,),approved_operation_id=self.pub.operation_id)
        with self.db() as conn,conn.cursor() as cur:
            cur.execute('TRUNCATE guild.mc_action_grants CASCADE')
            self.store.installations.issue_grant(conn,self.pin,self.grants,self.grant)
        self.repo.retain_operation(self.pub,self.context,self.intent)

    def assert_denied(self, code='.'):
        with self.assertRaisesRegex(ActionContractError,code):self.publish()
        self.assertIsNone(self.head())
        with self.db() as conn,conn.cursor() as cur:
            cur.execute('SELECT count(*) FROM guild.mc_action_receipts WHERE operation_id=%s',(self.pub.operation_id,))
            self.assertEqual(cur.fetchone(),(0,))

    def test_concrete_enrolled_pipeline_exact_git_and_duplicate(self):
        self.assertEqual(self.evidence.author.session,self.issued['author'].credential_id)
        self.assertNotEqual(self.evidence.author.session,self.subjects['author'].session_key)
        calls=[];send=self.target.send
        def counted(*args):calls.append(1);return send(*args)
        self.target.send=counted
        with ThreadPoolExecutor(max_workers=3) as pool:
            rows=list(pool.map(lambda _:self.publish(),range(3)))
        self.assertTrue({r['state'] for r in rows} <= {'dispatched','unknown','verified'})
        self.assertEqual(self.row()['state'],'verified')
        self.assertEqual(len(calls),1)
        self.assertEqual(len({r['receipt_id'] for r in rows}),1)
        self.assertEqual(self.head().strip().decode(),self.pub.result_revision)
        for path in self.kept.root.rglob('*'):
            if path.is_file():
                for token in self.tokens.values():self.assertNotIn(token.encode(),path.read_bytes())

    def test_revoke_after_seal_denies_each_required_credential(self):
        for role in ('author','test','review','publisher'):
            with self.subTest(role=role):
                conn=self.connect()
                try:
                    self.store.revoke(conn,self.pin,self.issued[role].credential_id);conn.commit()
                    self.assert_denied()
                    # Synthetic administrator restores fixture only for next subcase.
                    with conn.cursor() as cur:
                        cur.execute('UPDATE guild.mc_runtime_enrollments SET revoked_at=NULL WHERE credential_id=%s',
                                    (self.issued[role].credential_id,))
                    conn.commit()
                finally:conn.close()

    def test_expired_reviewer_after_seal_denied(self):
        with self.db() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",
                        (self.issued['review'].credential_id,))
        self.assert_denied()

    def test_current_qualification_and_policy_required_after_seal(self):
        self.qualification_allowed=False;self.assert_denied()
        self.qualification_allowed=True
        self.policy=replace(self.policy,version='new-policy');self.assert_denied()

    def test_missing_assignment_denies_retained_work(self):
        self.task['assignments']=[r for r in self.task['assignments'] if r['role']!='verifier']
        self.write_task(self.task);self.assert_denied()

    def test_changed_assignment_interval_denies_even_without_control_bump(self):
        self.task['assignments'][1]['command_id']='replacement-assignment'
        self.write_task(self.task);self.assert_denied()

    def test_public_credential_id_cannot_authenticate_broker(self):
        with self.assertRaises(ActionContractError):
            self.broker.deliver(self.issued['review'].credential_id,'review',self.pub)
        with self.assertRaises(ActionContractError):
            self.broker.deliver(self.tokens['author'],'review',self.pub)

    def test_worker_publication_substitution_fails_current_scope(self):
        for change in ({'task_id':'another-task'},{'principal_id':'another-owner'},{'restore_epoch':str(uuid4())},
                       {'control_version':'99:1'},{'required_checks':('waived',)}):
            with self.subTest(fields=list(change)),self.assertRaises(ActionContractError):
                self.adapter.resolve(self.tokens['review'],'review',replace(self.pub,**change))

    def test_delivery_is_bound_to_exact_operation_and_target(self):
        changed=replace(self.pub,operation_id=str(uuid4()),target='other-target',quality_ref=str(uuid4()))
        with self.assertRaises((ActionContractError,SourceRefused)):
            self.broker.review(self.tokens['review'],changed,verdict='approved',blocking_findings=(),report=b'not delivered')

    def test_different_role_credentials_same_runtime_are_not_independent(self):
        author=self.subjects['author']
        reviewer=replace(self.subjects['review'],runtime_id=author.runtime_id,
                         instance_id=author.instance_id,session_key=author.session_key)
        with self.db() as conn:self.enroll(conn,'review',reviewer)
        self.fresh_evidence();self.assert_denied()

    def test_policy_family_and_failure_domain_separation(self):
        author=self.subjects['author']
        reviewer=replace(self.subjects['review'],session_key='new-review',family=author.family,failure_domain=author.failure_domain)
        with self.db() as conn:self.enroll(conn,'review',reviewer)
        self.fresh_evidence();self.assert_denied()

    def test_restore_denies_dispatch_but_current_observer_records_truth(self):
        from test_publisher_postgres import Crash
        original=self.target.send
        def crash(*args):original(*args);raise Crash()
        self.target.send=crash
        with self.assertRaises(Crash):self.publish()
        self.expire()
        successor=replace(self.pin,epoch=str(uuid4()))
        with self.db() as conn:
            self.store.installations.rotate(conn,self.pin,successor)
            self.enroll(conn,'verifier',replace(self.subjects['verifier'],session_key='restored-observer'),
                        pin=successor,observation_only=True)
        self.adapter.pin=successor
        self.assertEqual(self.reconcile()['state'],'verified')
        with self.assertRaises(ActionContractError):self.publish()

    def test_readback_needs_separate_verifier_but_not_revoked_work(self):
        from test_publisher_postgres import Crash
        original=self.target.send
        def crash(*args):original(*args);raise Crash()
        self.target.send=crash
        with self.assertRaises(Crash):self.publish()
        self.expire()
        with self.db() as conn:
            for role in ('author','review','publisher'):self.store.revoke(conn,self.pin,self.issued[role].credential_id)
        self.assertEqual(self.reconcile()['state'],'verified')
        self.tokens['verifier']=self.tokens['publisher']
        with self.assertRaises(ActionContractError):self.reconcile()

    def test_enrollment_locks_held_until_dispatch_commit(self):
        entered=threading.Event();finished=threading.Event()
        def revoke():
            entered.set()
            with self.db() as conn,conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout='150ms'")
                with self.assertRaises(psycopg2.errors.LockNotAvailable):
                    self.store.revoke(conn,self.pin,self.issued['review'].credential_id)
                conn.rollback()
            finished.set()
        with self.repo.transaction_guard(),self.db() as conn:
            self.repo.execution(conn,self.pub)
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(revoke)
                self.assertTrue(entered.wait(2));self.assertTrue(finished.wait(2));future.result()
        with self.db() as conn:self.store.revoke(conn,self.pin,self.issued['review'].credential_id)
        self.assert_denied()

    def test_expiry_during_effect_preparation_rolls_back_dispatch(self):
        original=self.service.receipts.dispatch
        def dispatch(conn,*args,**kwargs):
            result=original(conn,*args,**kwargs)
            # Simulate the DB clock crossing expiry after initial checks. The
            # same borrowed transaction sees it; final validation must roll back.
            with conn.cursor() as cur:
                cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",
                            (self.issued['review'].credential_id,))
            return result
        self.service.receipts.dispatch=dispatch
        self.assert_denied()

    def test_old_seal_cannot_authorize_changed_target_even_with_new_delivery(self):
        changed=replace(self.pub,operation_id=str(uuid4()),target='different-target')
        # First-class broker refuses to reuse the quality reference, before a
        # new delivery can be used to relabel an earlier review/test action.
        with self.assertRaisesRegex(ActionContractError,'immutable_conflict'):
            self.broker.deliver(self.tokens['review'],'review',changed)
        # Trusted repository also checks binding even if a caller skipped broker.
        with self.repo.transaction_guard(),self.db() as conn:
            with self.assertRaisesRegex(ActionContractError,'quality_publication_changed'):
                self.adapter.authenticate(conn,changed,'execute')

    def test_stop_after_seal_denies_new_dispatch(self):
        self.write_task({**self.task,'state':'canceled','revision':2,'fence_generation':2})
        self.assert_denied()

    def persistent_stop(self,kind='task',target=None):
        from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
        with self.repo.transaction_guard(),self.db() as conn:
            return ScopedControls().command(conn,self.pin,self.pub.principal_id,
                Command(str(uuid4()),Target(kind,target or self.pub.task_id),'stop',0,
                        'synthetic-owner','synthetic-target-version'))

    def test_persistent_controls_deny_publication_without_changing_task(self):
        from core.minimoi_actions.scoped_control import ScopedControls,Command,Target
        for kind,target in (('task',self.pub.task_id),('subtree',self.pub.task_id),
                            ('seat','author'),('seat','publisher'),('installation',self.pin.installation)):
            with self.subTest(kind=kind,target=target):
                self.persistent_stop(kind,target)
                self.assert_denied()
                with self.repo.transaction_guard(),self.db() as conn:
                    ScopedControls().command(conn,self.pin,self.pub.principal_id,
                        Command(str(uuid4()),Target(kind,target),'resume',1,
                                'synthetic-owner','synthetic-target-version'))

    def test_persistent_stop_after_external_send_does_not_block_reconciliation(self):
        from test_publisher_postgres import Crash
        calls=[];original=self.target.send
        def crash(*args):calls.append(1);original(*args);raise Crash()
        self.target.send=crash
        with self.assertRaises(Crash):self.publish()
        self.persistent_stop('installation',self.pin.installation)
        self.expire()
        self.assertEqual(self.reconcile()['state'],'verified')
        self.assertEqual(calls,[1])

    def test_revoked_observer_cannot_reconcile(self):
        self.publish()
        with self.db() as conn:self.store.revoke(conn,self.pin,self.issued['verifier'].credential_id)
        with self.assertRaises(ActionContractError):self.reconcile()

    def renew_author(self, **changes):
        old=self.issued['author']
        with self.db() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",
                        (old.credential_id,))
            self.enroll(conn,'author',replace(self.subjects['author'],instance_id='renewed-boot-'+uuid4().hex,
                        session_key='renewed-session-'+uuid4().hex, **changes))
        return old

    def test_expired_author_new_session_adopts_same_bytes_preserving_original_provenance(self):
        original=self.kept.resolve(self.pub.scope[:2],'producer',[self.pub.task_id,self.pub.artifact_sha256])
        old_pub=self.pub;old=self.renew_author()
        self.assert_denied()
        with self.assertRaisesRegex(ActionContractError,'immutable_conflict'):
            self.broker.submit(self.tokens['author'],self.pub,self.kept.get(self.pub.artifact_sha256))
        self.fresh_evidence(adopt=True)
        self.assertEqual(self.pub.artifact_sha256,old_pub.artifact_sha256)
        self.assertEqual(self.pub.task_id,old_pub.task_id)
        self.assertEqual(self.kept.resolve(self.pub.scope[:2],'producer',[self.pub.task_id,self.pub.artifact_sha256]),original)
        adoption=json.loads(self.kept.resolve(self.pub.scope[:2],'adoption',self.pub.quality_ref))
        self.assertEqual(adoption['original_producer']['session'],old.credential_id)
        self.assertEqual(adoption['adopter']['session'],self.issued['author'].credential_id)
        self.assertEqual(self.publish()['state'],'verified')
        with self.assertRaisesRegex(ActionContractError,'not_authenticated'):
            self.service.publish(*old_pub.scope)

    def test_adoption_requires_author_role_and_actual_exact_delivery(self):
        old=self.renew_author()
        fresh=replace(self.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()))
        with self.assertRaises(ActionContractError):self.broker.adopt(self.tokens['review'],fresh,report=b'not author')
        with self.assertRaises(ActionContractError):self.broker.adopt(old.token,fresh,report=b'expired')
        with self.assertRaises(SourceRefused):self.broker.adopt(self.tokens['author'],fresh,report=b'not delivered')
        self.broker.deliver(self.tokens['author'],'author',fresh)
        self.broker.adopt(self.tokens['author'],fresh,report=b'Current exact artifact attestation.')
        with self.assertRaises(SourceRefused):
            self.broker.seal(fresh,author_token=self.tokens['author'],review_tokens=(self.tokens['review'],))
        self.assertIsNone(self.head())

    def test_adoption_does_not_refresh_old_sealed_quality(self):
        self.renew_author()
        self.broker.deliver(self.tokens['author'],'author',self.pub)
        self.broker.adopt(self.tokens['author'],self.pub,report=b'New current author.')
        # Even valid new attestation cannot overwrite the old sealed identity.
        with self.assertRaisesRegex(ActionContractError,'immutable_conflict'):
            self.broker.seal(self.pub,author_token=self.tokens['author'],review_tokens=(self.tokens['review'],))
        self.assert_denied()

    def test_revoked_new_adopter_after_fresh_seal_cannot_publish(self):
        self.renew_author();self.fresh_evidence(adopt=True)
        with self.db() as conn:self.store.revoke(conn,self.pin,self.issued['author'].credential_id)
        self.assert_denied()

    def test_adoption_report_and_request_are_immutable(self):
        self.renew_author();self.fresh_evidence(adopt=True)
        with self.assertRaisesRegex(ActionContractError,'immutable_conflict'):
            self.broker.adopt(self.tokens['author'],self.pub,report=b'Replaced report')
        with self.assertRaisesRegex(ActionContractError,'immutable_conflict'):
            self.broker.deliver(self.tokens['author'],'author',replace(self.pub,target='different-target'))

    def test_different_actor_assignment_cannot_relabel_original_producer_via_adoption(self):
        self.renew_author()
        self.task['holder']='reviewer';self.task['assignments'][0]['seat']='reviewer'
        self.write_task(self.task)
        _,reference=assignment(self.journal,self.pub,'author','personal',executing=True)
        with self.db() as conn:
            self.enroll(conn,'author',replace(self.subjects['author'],actor_id='reviewer',assignment_ref=reference,
                         session_key='other-current-author'))
        fresh=replace(self.pub,operation_id=str(uuid4()),quality_ref=str(uuid4()))
        self.broker.deliver(self.tokens['author'],'author',fresh)
        with self.assertRaisesRegex(ActionContractError,'adoption_author_mismatch'):
            self.broker.adopt(self.tokens['author'],fresh,report=b'I cannot replace the original actor')

    def test_two_fresh_adoptions_do_not_change_one_original_producer(self):
        original=self.kept.resolve(self.pub.scope[:2],'producer',[self.pub.task_id,self.pub.artifact_sha256])
        self.renew_author();self.fresh_evidence(adopt=True)
        first=self.pub
        self.renew_author();self.fresh_evidence(adopt=True)
        self.assertEqual(self.kept.resolve(self.pub.scope[:2],'producer',[self.pub.task_id,self.pub.artifact_sha256]),original)
        self.assertEqual(json.loads(self.kept.resolve(self.pub.scope[:2],'adoption',first.quality_ref))['original_producer'],
                         json.loads(original))
        self.assertEqual(self.publish()['state'],'verified')
        with self.assertRaises(ActionContractError):self.service.publish(*first.scope)

    def test_adoption_cannot_make_original_producer_runtime_an_independent_reviewer(self):
        origin=self.subjects['author']
        self.renew_author()
        with self.db() as conn:
            self.enroll(conn,'review',replace(self.subjects['review'],runtime_id=origin.runtime_id,
                         instance_id=origin.instance_id,session_key=origin.session_key))
        self.fresh_evidence(adopt=True)
        self.assert_denied('session_not_independent')

    def test_adoption_preserves_original_family_independence(self):
        origin=self.subjects['author']
        self.renew_author(family='new-author-family')
        with self.db() as conn:
            self.enroll(conn,'review',replace(self.subjects['review'],family=origin.family,session_key='new-family-review'))
        self.fresh_evidence(adopt=True)
        self.assert_denied('review_family_not_independent')

    def test_adoption_preserves_original_failure_domain_independence(self):
        origin=self.subjects['author']
        self.renew_author(failure_domain='new-author-domain')
        with self.db() as conn:
            self.enroll(conn,'review',replace(self.subjects['review'],failure_domain=origin.failure_domain,session_key='new-domain-review'))
        self.fresh_evidence(adopt=True)
        self.assert_denied('failure_domain_not_independent')

    def test_missing_historical_provenance_interface_holds_adopted_publication(self):
        self.renew_author();self.fresh_evidence(adopt=True)
        self.adapter.enrollments.read_provenance=None
        self.assert_denied('original_provenance_unavailable')

    def test_original_runtime_cannot_be_its_own_test_executor_after_adoption(self):
        origin=self.subjects['author']
        self.renew_author()
        with self.db() as conn:
            self.enroll(conn,'test',replace(self.subjects['test'],runtime_id=origin.runtime_id,
                         instance_id=origin.instance_id,session_key=origin.session_key))
        self.fresh_evidence(adopt=True)
        self.assert_denied('session_not_independent')
