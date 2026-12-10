"""Synthetic observed profiles only; no real provider is qualified by these tests."""
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import unittest
import psycopg2
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from postgres_fixture_support import DSN,PostgresFixture
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.enrollment import Subject
from core.minimoi_actions.installation import EpochPin,InstallationAuthority
from core.minimoi_actions.qualification import QualificationStore


@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class QualificationTests(PostgresFixture,unittest.TestCase):
    migrations=('core/minimoi_actions/sql/004_action_receipts.sql',
                'core/minimoi_actions/sql/005_action_grants.sql',
                'core/minimoi_actions/sql/007_installation_authority.sql',
                'core/minimoi_actions/sql/009_observed_qualification.sql')

    def setUp(self):
        self.store=QualificationStore();self.install=InstallationAuthority()
        self.pin=EpochPin('synthetic-'+uuid4().hex,'dev',str(uuid4()))
        self.subject=Subject('owner','task','author','runtime','boot','author',
            'session','run','dispatch',1,'qualification-'+uuid4().hex,'assignment','policy','family','host')
        self.expected=dict(profile='synthetic.transport',runtime_digest='a'*64)
        with self.connect() as conn:
            self.install.initialize(conn,self.pin);self.install.activate(conn,self.pin)
            self.record(conn)

    def record(self,conn,subject=None,pin=None,**changes):
        now=datetime.now(timezone.utc)
        args=dict(self.expected,observer='independent-observer',evidence_ref='retained:synthetic',
                  evidence=b'synthetic evidence only',observed_at=now,expires_at=now+timedelta(minutes=10))
        args.update(changes)
        self.store.record(conn,pin or self.pin,subject or self.subject,**args)

    def test_exact_profile_subject_and_configuration_required(self):
        with self.connect() as conn:
            self.assertTrue(self.store.check(conn,self.pin,self.subject,**self.expected))
        for subject in (replace(self.subject,task_id='other'),replace(self.subject,instance_id='new-boot'),
                        replace(self.subject,policy_version='new-policy'),replace(self.subject,family='other')):
            with self.connect() as conn,self.assertRaises(ActionContractError):
                self.store.check(conn,self.pin,subject,**self.expected)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,self.pin,self.subject,**dict(self.expected,profile='real.provider'))
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,self.pin,self.subject,**dict(self.expected,runtime_digest='b'*64))

    def test_revoked_or_expired_observation_cannot_qualify(self):
        with self.connect() as conn:
            self.store.revoke(conn,self.pin,self.subject.qualification_ref)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,self.pin,self.subject,**self.expected)
        other=replace(self.subject,qualification_ref='qualification-'+uuid4().hex)
        with self.connect() as conn:
            self.record(conn,other)
            with conn.cursor() as cur:
                cur.execute("UPDATE guild.mc_observed_qualifications SET observed_at=clock_timestamp()-interval '2 minutes', expires_at=clock_timestamp()-interval '1 minute' WHERE qualification_ref=%s",(other.qualification_ref,))
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,self.pin,other,**self.expected)

    def test_restore_observer_is_separate_and_never_upgrades_to_execution(self):
        successor=replace(self.pin,epoch=str(uuid4()))
        observer=replace(self.subject,role='verifier',qualification_ref='qualification-'+uuid4().hex)
        with self.connect() as conn:
            self.install.rotate(conn,self.pin,successor)
            self.record(conn,observer,successor,observation_only=True)
            self.assertTrue(self.store.check(conn,successor,observer,mode='reconcile',**self.expected))
            self.install.activate(conn,successor)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,successor,observer,**self.expected)
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,successor,self.subject,**self.expected)

    def test_observation_import_is_bounded_and_borrowed(self):
        for changes in (dict(evidence=b''),dict(observer='author'),dict(runtime_digest='bad'),
                        dict(expires_at=datetime.now(timezone.utc)+timedelta(days=2))):
            with self.connect() as conn,self.assertRaises(ActionContractError):
                self.record(conn,**changes)
        other=replace(self.subject,qualification_ref='qualification-'+uuid4().hex)
        conn=self.connect()
        try:
            self.record(conn,other);conn.rollback()
        finally:conn.close()
        with self.connect() as conn,self.assertRaises(ActionContractError):
            self.store.check(conn,self.pin,other,**self.expected)


    def test_reference_is_immutable_and_cross_installation_is_denied(self):
        with self.connect() as conn,self.assertRaises(psycopg2.errors.UniqueViolation):
            self.record(conn,evidence=b'different report')
        other=EpochPin('other-'+uuid4().hex,'dev',str(uuid4()))
        with self.connect() as conn:
            self.install.initialize(conn,other);self.install.activate(conn,other)
        for pin in (other,replace(self.pin,environment='prod')):
            with self.connect() as conn,self.assertRaises(ActionContractError):
                self.store.check(conn,pin,self.subject,**self.expected)

    def test_qualification_expiry_is_checked_after_row_lock_wait(self):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_observed_qualifications SET expires_at=clock_timestamp()+interval '500 milliseconds' WHERE qualification_ref=%s",
                        (self.subject.qualification_ref,))
        held=self.connect()
        pid=[]
        ready=threading.Event()
        def authenticate_waiter():
            with self.connect() as conn:
                pid.append(conn.get_backend_pid());ready.set()
                return self.store.check(conn,self.pin,self.subject,**self.expected)
        try:
            with held.cursor() as cur:
                cur.execute('SELECT qualification_ref FROM guild.mc_observed_qualifications WHERE qualification_ref=%s FOR UPDATE',
                            (self.subject.qualification_ref,))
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
                        cur.execute("SELECT pg_sleep(GREATEST(0,EXTRACT(EPOCH FROM expires_at-clock_timestamp()))+0.05) FROM guild.mc_observed_qualifications WHERE qualification_ref=%s",
                                    (self.subject.qualification_ref,))
                finally:
                    held.commit()
                with self.assertRaisesRegex(ActionContractError,'qualification_unavailable'):
                    future.result(timeout=3)
        finally:
            held.close()
