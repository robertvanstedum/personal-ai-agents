"""Real transaction/revocation tests; synthetic sessions, no provider sign-ins."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import unittest
import threading
import time
from uuid import uuid4

import psycopg2
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.enrollment import EnrollmentStore, Subject
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from postgres_fixture_support import DSN, PostgresFixture


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class EnrollmentTests(PostgresFixture, unittest.TestCase):
    migrations = ('core/minimoi_actions/sql/004_action_receipts.sql',
                  'core/minimoi_actions/sql/005_action_grants.sql',
                  'core/minimoi_actions/sql/007_installation_authority.sql',
                  'core/minimoi_actions/sql/008_runtime_enrollment.sql')

    def setUp(self):
        self.store = EnrollmentStore()
        self.authority = InstallationAuthority()
        self.pin = EpochPin('synthetic-install-' + uuid4().hex, 'dev', str(uuid4()))
        self.subject = Subject('owner','task-1','author','runtime-1','boot-1','claude-code',
                               'session-1','run-1','dispatch-1',1,'qualification-1',
                               'assignment-1','policy-1','claude','worker-a')
        with self.connect() as conn:
            self.authority.initialize(conn,self.pin)
            self.authority.activate(conn,self.pin)
            self.credential = self.issue(conn)

    def issue(self,conn,subject=None):
        return self.store.issue(conn,self.pin,subject or self.subject,
                                expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))

    def auth(self,conn,**changes):
        args=dict(pin=self.pin,token=self.credential.token,principal='owner',task_id='task-1',
                  role='author',assignment_ref='assignment-1',policy_version='policy-1')
        args.update(changes)
        return self.store.authenticate(conn,**args)

    def test_authenticated_identity_is_derived_from_stored_session(self):
        with self.connect() as conn:
            found=self.auth(conn)
            self.assertEqual(found,self.subject)
            call=found.runtime_call('dev')
            self.assertEqual((call.identity.instance_id,call.session_key,call.generation),
                             ('boot-1','session-1',1))
            with conn.cursor() as cur:
                cur.execute('SELECT token_sha256,subject::text FROM guild.mc_runtime_enrollments WHERE credential_id=%s',
                            (self.credential.credential_id,))
                stored=cur.fetchone()
                self.assertNotIn(self.credential.token,str(stored))
                self.assertEqual(len(stored[0]),64)
        self.assertNotIn(self.credential.token,repr(self.credential))

    def test_token_cannot_select_another_scope_role_or_assignment(self):
        for changes in ({'principal':'other'},{'task_id':'task-2'},{'role':'reviewer'},
                        {'assignment_ref':'assignment-2'},{'policy_version':'policy-2'},
                        {'token':'x'*43},{'token':'malformed'}):
            with self.subTest(changes=list(changes)),self.connect() as conn:
                with self.assertRaises(ActionContractError):
                    self.auth(conn,**changes)

    def test_evidence_id_revalidation_is_scoped_live_and_not_bearer_auth(self):
        args=dict(principal='owner',task_id='task-1',role='author',
                  assignment_ref='assignment-1',policy_version='policy-1')
        with self.connect() as conn:
            cid,subject=self.store.authenticate_credential(conn,self.pin,self.credential.token,**args)
            self.assertEqual((cid,subject),(self.credential.credential_id,self.subject))
            self.assertEqual(self.store.check_credential(conn,self.pin,cid,**args),subject)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.auth(conn,token=cid)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check_credential(conn,self.pin,cid,**dict(args,task_id='other'))
        with self.connect() as conn:
            self.store.revoke(conn,self.pin,cid)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check_credential(conn,self.pin,cid,**args)

    def test_historical_provenance_survives_revocation_restore_but_never_authenticates(self):
        successor=replace(self.pin,epoch=str(uuid4()))
        cid=self.credential.credential_id
        with self.connect() as conn:
            self.store.revoke(conn,self.pin,cid)
            self.authority.rotate(conn,self.pin,successor)
        args=dict(principal='owner',task_id='task-1')
        with self.connect() as conn:
            self.assertEqual(self.store.read_provenance(conn,successor,cid,**args),self.subject)
        for changes in ({'principal':'other'},{'task_id':'other'},{'role':'reviewer'}):
            with self.connect() as conn,self.assertRaises(ActionContractError):
                self.store.read_provenance(conn,successor,cid,**dict(args,**changes))
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.read_provenance(conn,self.pin,cid,**args)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.auth(conn,pin=successor)

    def test_live_revocation_rejects_same_cached_token_and_retains_tombstone(self):
        with self.connect() as conn:
            self.auth(conn)
        with self.connect() as conn:
            self.store.revoke(conn,self.pin,self.credential.credential_id)
            self.store.revoke(conn,self.pin,self.credential.credential_id)
        with self.connect() as conn:
            with self.assertRaisesRegex(ActionContractError,'not_authenticated'):
                self.auth(conn)
            with conn.cursor() as cur:
                cur.execute('SELECT revoked_at IS NOT NULL FROM guild.mc_runtime_enrollments WHERE credential_id=%s',
                            (self.credential.credential_id,))
                self.assertEqual(cur.fetchone(),(True,))

    def test_expired_credentials_are_refused_using_database_clock(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()-interval '1 second' WHERE credential_id=%s",
                        (self.credential.credential_id,))
        with self.connect() as conn:
            with self.assertRaisesRegex(ActionContractError,'not_authenticated'):
                self.auth(conn)

    def test_rotated_epoch_never_rebinds_old_credential(self):
        successor=replace(self.pin,epoch=str(uuid4()))
        with self.connect() as conn:
            self.authority.rotate(conn,self.pin,successor)
            self.authority.activate(conn,successor)
        for pin in (self.pin,successor):
            with self.connect() as conn,self.assertRaises(ActionContractError):
                self.auth(conn,pin=pin)

    def test_quarantine_allows_only_previously_issued_verifier_observation(self):
        with self.connect() as conn:
            verifier=self.issue(conn,replace(self.subject,role='verifier',session_key='verifier-session'))
            with conn.cursor() as cur:
                cur.execute('UPDATE guild.mc_installations SET active=false WHERE installation=%s AND environment=%s',
                            (self.pin.installation,self.pin.environment))
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'quarantined'):
            self.auth(conn)
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'mode_invalid'):
            self.auth(conn,mode='reconcile')
        with self.connect() as conn:
            subject=self.auth(conn,token=verifier.token,role='verifier',mode='reconcile')
            self.assertEqual(subject.role,'verifier')

    def test_issuance_rollback_and_duplicate_session_do_not_create_new_identity(self):
        conn=self.connect()
        try:
            lost=self.issue(conn,replace(self.subject,session_key='rolled-back'))
            conn.rollback()
        finally:
            conn.close()
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'not_authenticated'):
            self.auth(conn,token=lost.token)
        with self.connect() as conn,self.assertRaises(psycopg2.errors.UniqueViolation):
            self.issue(conn)

    def test_restored_quarantine_can_enroll_observer_without_enabling_execution(self):
        successor=replace(self.pin,epoch=str(uuid4()))
        with self.connect() as conn:
            self.authority.rotate(conn,self.pin,successor)
        verifier=replace(self.subject,role='verifier',session_key='restore-verifier')
        expiry=datetime.now(timezone.utc)+timedelta(minutes=10)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.issue(conn,successor,self.subject,expires_at=expiry,observation_only=True)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.issue(conn,successor,self.subject,expires_at=expiry)
        with self.connect() as conn:
            credential=self.store.issue(conn,successor,verifier,expires_at=expiry,observation_only=True)
            found=self.auth(conn,pin=successor,token=credential.token,role='verifier',mode='reconcile')
            self.assertEqual(found,verifier)
            self.authority.activate(conn,successor)
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'observation_only'):
            self.auth(conn,pin=successor,token=credential.token,role='verifier')

    def test_autocommit_and_unbounded_expiry_are_refused(self):
        conn=self.connect()
        try:
            conn.autocommit=True
            with self.assertRaises(ValueError):
                self.auth(conn)
        finally:
            conn.close()
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'expiry_invalid'):
            self.store.issue(conn,self.pin,replace(self.subject,session_key='too-long'),
                             expires_at=datetime.now(timezone.utc)+timedelta(hours=2))

    def test_revocation_cannot_pass_an_inflight_admission_transaction(self):
        held=self.connect()
        def revoke_while_locked():
            with self.connect() as conn,conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout='150ms'")
                self.store.revoke(conn,self.pin,self.credential.credential_id)
        try:
            self.auth(held)
            with ThreadPoolExecutor(max_workers=1) as pool:
                blocked=pool.submit(revoke_while_locked)
                with self.assertRaises(psycopg2.errors.LockNotAvailable):
                    blocked.result(timeout=3)
            held.commit()
        finally:
            held.close()
        with self.connect() as conn:
            self.store.revoke(conn,self.pin,self.credential.credential_id)
        with self.connect() as conn,self.assertRaisesRegex(ActionContractError,'not_authenticated'):
            self.auth(conn)

    def test_credential_expiry_is_checked_after_row_lock_wait(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '500 milliseconds' WHERE credential_id=%s",
                        (self.credential.credential_id,))
        held=self.connect()
        pid=[]
        ready=threading.Event()
        def authenticate_waiter():
            with self.connect() as conn:
                pid.append(conn.get_backend_pid());ready.set()
                return self.auth(conn)
        try:
            with held.cursor() as cur:
                cur.execute('SELECT credential_id FROM guild.mc_runtime_enrollments WHERE credential_id=%s FOR UPDATE',
                            (self.credential.credential_id,))
            with ThreadPoolExecutor(max_workers=1) as pool:
                future=pool.submit(authenticate_waiter)
                try:
                    self.assertTrue(ready.wait(1))
                    deadline=time.monotonic()+2
                    waiting=False
                    while time.monotonic()<deadline and not waiting:
                        with self.connect() as conn,conn.cursor() as cur:
                            cur.execute("SELECT wait_event_type='Lock' FROM pg_stat_activity WHERE pid=%s",(pid[0],))
                            waiting=cur.fetchone()==(True,)
                        if not waiting:time.sleep(.01)
                    self.assertTrue(waiting,'admission must really wait on the credential row')
                    with self.connect() as conn,conn.cursor() as cur:
                        cur.execute("SELECT pg_sleep(GREATEST(0,EXTRACT(EPOCH FROM expires_at-clock_timestamp()))+0.05) FROM guild.mc_runtime_enrollments WHERE credential_id=%s",
                                    (self.credential.credential_id,))
                finally:
                    held.commit()
                with self.assertRaisesRegex(ActionContractError,'not_authenticated'):
                    future.result(timeout=3)
        finally:
            held.close()
