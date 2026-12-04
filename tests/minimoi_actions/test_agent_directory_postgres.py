"""Actual borrowed PG transactions; synthetic enrollment, never provider proof."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
import threading
import time
import unittest
from uuid import uuid4

from postgres_fixture_support import DSN, PostgresFixture
from core.minimoi_actions.agent_directory import AgentDirectory, Card, InstalledRoute
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.installation import EpochPin, InstallationAuthority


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


@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class DirectoryTests(PostgresFixture,unittest.TestCase):
    migrations=('core/minimoi_actions/sql/001_runtime_bindings.sql',
                'core/minimoi_actions/sql/004_action_receipts.sql',
                'core/minimoi_actions/sql/005_action_grants.sql',
                'core/minimoi_actions/sql/007_installation_authority.sql',
                'core/minimoi_actions/sql/011_agent_directory.sql')

    @classmethod
    def tearDownClass(cls):cleanup_directory_fixture(cls)

    def setUp(self):
        self.pin=EpochPin('directory-'+uuid4().hex,'dev',str(uuid4()))
        self.card=Card('Managed Claude','anthropic','managed_session','rpc-v1','research-v1','host-a',
            ('agent_request','task'),('request.review','task.research'),('personal',))
        self.d=AgentDirectory((InstalledRoute('rpc-v1','research-v1',self.card.work_kinds,self.card.operations,
            (('agent_request','request.review'),('task','task.research'))),))
        self.seat='claude-managed';self.principal='owner'
        with self.connect() as c:
            InstallationAuthority().initialize(c,self.pin);InstallationAuthority().activate(c,self.pin)
        self.put()

    def put(self,seat=None,card=None,expected=0,rid=None):
        with self.connect() as c:
            return self.d.put_card(c,self.pin,self.principal,seat or self.seat,card or self.card,
                                   request_id=rid or str(uuid4()),expected_version=expected)

    def now(self):
        with self.connect() as c,c.cursor() as q:
            q.execute('SELECT clock_timestamp()');return q.fetchone()[0]

    def issue(self,seconds=300,session_id=None,runtime=None):
        with self.connect() as c:
            return self.d.enroll(c,self.pin,self.principal,self.seat,1,session_id=session_id or str(uuid4()),
                runtime_id=runtime or 'runtime-'+uuid4().hex,instance_id='boot-'+uuid4().hex,session_key='session-'+uuid4().hex,
                host_reference='host-a',expires_at=self.now()+timedelta(seconds=seconds))

    def auth(self,issued,pin=None,principal=None):
        with self.connect() as c:
            return self.d.authenticate(c,pin or self.pin,principal or self.principal,issued.identity.enrollment_session_id,
                issued.token,expected_seat=self.seat,expected_revision=1)

    def test_same_directory_chat_and_task_no_readiness(self):
        with self.connect() as c:
            a=self.d.resolve(c,self.pin,self.principal,self.seat,1,work_kind='agent_request',operation='request.review',read_scopes=('personal',))
            b=self.d.resolve(c,self.pin,self.principal,self.seat,1,work_kind='task',operation='task.research',read_scopes=('personal',))
        self.assertEqual(a,b);self.assertEqual(a['availability'],'unknown')
        self.assertEqual(a['qualification'],'not_checked')
        with self.assertRaisesRegex(ActionContractError,'operation_unsupported'):
            with self.connect() as c:self.d.resolve(c,self.pin,self.principal,self.seat,1,
                work_kind='agent_request',operation='task.research',read_scopes=('personal',))
        self.put(seat='claude-desktop',card=replace(self.card,execution_mode='enrolled_workbench'))
        with self.connect() as c:
            page=self.d.list_seats(c,self.pin,self.principal,read_scopes=('personal',),limit=1)
            following=self.d.list_seats(c,self.pin,self.principal,read_scopes=('personal',),after=page['next_after'])
            self.assertNotEqual(page['items'][0]['seat_id'],following['items'][0]['seat_id'])
            self.assertEqual(self.d.list_seats(c,self.pin,self.principal,read_scopes=('other',))['items'],[])

    def test_card_cas_replay_and_historical_preservation(self):
        rid=str(uuid4());new=replace(self.card,label='Updated')
        a=self.put(card=new,expected=1,rid=rid);self.assertEqual(a,self.put(card=new,expected=1,rid=rid))
        with self.assertRaisesRegex(ActionContractError,'reused'):self.put(card=self.card,expected=1,rid=rid)
        with self.assertRaisesRegex(ActionContractError,'version_changed'):self.put(expected=1)
        with self.connect() as c:
            old=self.d.read_card(c,self.pin,self.principal,self.seat,1,read_scopes=('personal',))
            self.assertEqual(old['card']['label'],'Managed Claude')
            with self.assertRaisesRegex(ActionContractError,'not_current'):
                self.d.resolve(c,self.pin,self.principal,self.seat,1,work_kind='task',operation='task.research',read_scopes=('personal',))

    def test_real_session_auth_no_plaintext_db_or_relabel(self):
        issued=self.issue();self.assertEqual(self.auth(issued),issued.identity)
        with self.connect() as c,c.cursor() as q:
            q.execute('SELECT row_to_json(s)::text FROM guild.mc_runtime_sessions s WHERE enrollment_session_id=%s',(issued.identity.enrollment_session_id,))
            self.assertNotIn(issued.token,q.fetchone()[0])
        with self.assertRaises(ActionContractError):self.auth(issued,principal='other')
        with self.assertRaisesRegex(ActionContractError,'already_exists'):self.issue(session_id=issued.identity.enrollment_session_id)

    def test_card_replacement_invalidates_session(self):
        issued=self.issue();self.put(card=replace(self.card,label='New revision'),expected=1)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.auth(issued)

    def test_disable_reenable_never_resurrects_session(self):
        issued=self.issue();rid=str(uuid4())
        with self.connect() as c:
            first=self.d.set_enabled(c,self.pin,self.principal,self.seat,enabled=False,request_id=rid,expected_version=1)
        with self.connect() as c:
            self.assertEqual(first,self.d.set_enabled(c,self.pin,self.principal,self.seat,enabled=False,request_id=rid,expected_version=1))
            self.d.set_enabled(c,self.pin,self.principal,self.seat,enabled=True,request_id=str(uuid4()),expected_version=2)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.auth(issued)

    def test_renew_cas_and_revocation(self):
        issued=self.issue();until=issued.expires_at+timedelta(seconds=20)
        with self.connect() as c:
            self.assertEqual(until,self.d.renew(c,self.pin,self.principal,issued.identity.enrollment_session_id,issued.token,
                expected_expiry=issued.expires_at,expires_at=until))
            self.assertEqual(until,self.d.renew(c,self.pin,self.principal,issued.identity.enrollment_session_id,issued.token,
                expected_expiry=issued.expires_at,expires_at=until))
        with self.assertRaisesRegex(ActionContractError,'version_changed'):
            with self.connect() as c:self.d.renew(c,self.pin,self.principal,issued.identity.enrollment_session_id,issued.token,
                expected_expiry=issued.expires_at,expires_at=until+timedelta(seconds=1))
        with self.connect() as c:self.d.revoke(c,self.pin,self.principal,issued.identity.enrollment_session_id)
        with self.assertRaises(ActionContractError):self.auth(issued)

    def test_restore_cutover_and_immutable_history(self):
        issued=self.issue()
        with self.connect() as c:
            self.assertFalse(self.d.require_unified(c,self.pin));self.d.activate_cutover(c,self.pin,legacy_drained=True)
        successor=replace(self.pin,epoch=str(uuid4()))
        with self.connect() as c:
            InstallationAuthority().rotate(c,self.pin,successor)
            self.assertTrue(self.d.require_unified(c,successor))
        with self.assertRaises(ActionContractError):self.auth(issued)
        with self.assertRaises(ActionContractError):self.auth(issued,pin=successor)
        with self.connect() as c:InstallationAuthority().activate(c,successor)
        with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.auth(issued,pin=successor)
        with self.assertRaises(Exception):
            with self.connect() as c,c.cursor() as q:
                q.execute('DELETE FROM guild.mc_agent_directory_cutovers WHERE installation=%s',(self.pin.installation,))

    def test_observation_parent_during_restore_never_executes(self):
        successor=EpochPin(self.pin.installation,self.pin.environment,str(uuid4()))
        with self.connect() as c:InstallationAuthority().rotate(c,self.pin,successor)
        with self.connect() as c:
            issued=self.d.enroll(c,successor,self.principal,self.seat,1,session_id=str(uuid4()),
                runtime_id='observer-'+uuid4().hex,instance_id='boot-a',session_key='observe-a',
                host_reference='host-a',expires_at=self.now()+timedelta(seconds=300),observation_only=True)
        self.assertTrue(issued.identity.observation_only)
        with self.connect() as c:
            self.assertEqual(issued.identity,self.d.authenticate(c,successor,self.principal,
                issued.identity.enrollment_session_id,issued.token,expected_seat=self.seat,expected_revision=1,execute=False))
        with self.connect() as c:InstallationAuthority().activate(c,successor)
        with self.assertRaisesRegex(ActionContractError,'observation_only'):
            self.auth(issued,pin=successor)
        with self.assertRaisesRegex(Exception,'parent_session_immutable'):
            with self.connect() as c,c.cursor() as q:
                q.execute('UPDATE guild.mc_runtime_sessions SET enrollment_observation_only=false WHERE enrollment_session_id=%s',
                    (issued.identity.enrollment_session_id,))

    def test_quarantine_allows_containment_not_enable(self):
        issued=self.issue()
        with self.connect() as c,c.cursor() as q:
            q.execute('UPDATE guild.mc_installations SET active=false WHERE installation=%s',(self.pin.installation,))
        with self.connect() as c:
            self.d.set_enabled(c,self.pin,self.principal,self.seat,enabled=False,request_id=str(uuid4()),expected_version=1)
            self.d.revoke(c,self.pin,self.principal,issued.identity.enrollment_session_id)
        with self.assertRaisesRegex(ActionContractError,'quarantined'):
            with self.connect() as c:self.d.set_enabled(c,self.pin,self.principal,self.seat,enabled=True,request_id=str(uuid4()),expected_version=2)

    def test_borrowed_rollback_and_isolation(self):
        c=self.connect()
        try:
            self.d.put_card(c,self.pin,self.principal,'rolled-back',self.card,request_id=str(uuid4()),expected_version=0);c.rollback()
            c.set_session(isolation_level='REPEATABLE READ')
            with self.assertRaisesRegex(ActionContractError,'isolation_required'):self.d.list_seats(c,self.pin,self.principal,read_scopes=('personal',))
        finally:c.close()
        with self.connect() as c:
            self.assertEqual(len(self.d.list_seats(c,self.pin,self.principal,read_scopes=('personal',))['items']),1)

    def test_session_expiry_after_actual_row_lock_wait(self):
        issued=self.issue(seconds=1);locked=self.connect();entered=threading.Event()
        try:
            with locked.cursor() as q:q.execute('SELECT 1 FROM guild.mc_runtime_sessions WHERE enrollment_session_id=%s FOR UPDATE',(issued.identity.enrollment_session_id,))
            def auth():entered.set();return self.auth(issued)
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(auth);self.assertTrue(entered.wait(1));time.sleep(1.15);locked.commit()
                with self.assertRaisesRegex(ActionContractError,'session_unavailable'):future.result(3)
        finally:locked.close()

    def test_session_expiry_after_final_card_query(self):
        from unittest.mock import patch
        issued=self.issue(seconds=1);original=self.d._card
        def delayed(cur,*args):
            result=original(cur,*args);cur.execute('SELECT pg_sleep(1.1)');return result
        with patch.object(self.d,'_card',side_effect=delayed):
            with self.assertRaisesRegex(ActionContractError,'session_unavailable'):self.auth(issued)

    def test_card_and_session_identity_are_immutable_in_sql(self):
        issued=self.issue()
        statements=(('UPDATE guild.mc_agent_seat_cards SET digest=%s WHERE installation=%s',('bad',self.pin.installation)),
            ('UPDATE guild.mc_runtime_sessions SET instance_id=%s WHERE enrollment_session_id=%s',('new',issued.identity.enrollment_session_id)),
            ('DELETE FROM guild.mc_runtime_sessions WHERE enrollment_session_id=%s',(issued.identity.enrollment_session_id,)))
        for statement,args in statements:
            with self.subTest(statement=statement):
                with self.assertRaises(Exception):
                    with self.connect() as c,c.cursor() as q:q.execute(statement,args)
        self.assertEqual(self.auth(issued),issued.identity)

    def test_concurrent_card_cas_one_winner(self):
        def update(label):
            try:self.put(card=replace(self.card,label=label),expected=1);return True
            except ActionContractError:return False
        with ThreadPoolExecutor(2) as pool:self.assertEqual(sum(pool.map(update,('A','B'))),1)

    def test_legacy_session_cannot_be_auto_enrolled(self):
        runtime='legacy-'+uuid4().hex;key='session-key'
        with self.connect() as c,c.cursor() as q:
            q.execute('INSERT INTO guild.mc_runtime_sessions(environment,runtime_id,session_key,principal_id,actor_id) VALUES(%s,%s,%s,%s,%s)',('dev',runtime,key,self.principal,self.seat))
        with self.assertRaisesRegex(ActionContractError,'already_exists'):
            with self.connect() as c:self.d.enroll(c,self.pin,self.principal,self.seat,1,session_id=str(uuid4()),runtime_id=runtime,
                instance_id='boot',session_key=key,host_reference='host-a',expires_at=self.now()+timedelta(minutes=5))

    def test_new_vendor_unsupported_transport_and_public_secrets(self):
        self.put(seat='other-vendor',card=replace(self.card,family='new-vendor'))
        with self.assertRaisesRegex(ActionContractError,'unsupported'):self.put(seat='unsupported',card=replace(self.card,transport_ref='missing'))
        issued=self.issue()
        with self.connect() as c:
            public=repr(self.d.list_seats(c,self.pin,self.principal,read_scopes=('personal',)))
            self.assertNotIn(issued.token,public);self.assertNotIn(issued.identity.session_key,public)
