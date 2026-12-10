"""Synthetic signed HTTP + actual Journal/PostgreSQL owner ingress."""
import json
import unittest
from dataclasses import replace
from uuid import uuid4
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
import threading
import psycopg2
import requests

import tests.partnership.test_root_admission_postgres as fixture
from tests.partnership.test_root_admission_postgres import DSN, PostgresFixture
from tests.partnership.test_http_api import KEY, Spend, OwnerClient, bearer
from services.partnership_tasks.http_api import create_app, OWNER_AUDIENCE, OWNER_HEADER
from services.partnership_tasks.owner_controls import OwnerControls
from services.partnership_tasks.client import TaskClient, TaskServiceUnavailable
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import ScopedControls, ExecutionScope
from core.minimoi_actions.context import ActionContractError
from core import portal_assertion as PA

@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class OwnerControlsTests(PostgresFixture, unittest.TestCase):
    migrations = (*fixture.RootAdmissionTests.migrations,
                  'core/minimoi_actions/sql/007_installation_authority.sql',
                  'core/minimoi_actions/sql/010_scoped_controls.sql')
    setUpBase = fixture.RootAdmissionTests.setUp

    def setUp(self):
        self.setUpBase()
        self.pin = EpochPin('owner-fixture-' + str(uuid4()), 'dev', str(uuid4()))
        with self.connect() as conn: InstallationAuthority().initialize(conn, self.pin)
        self.adapter = OwnerControls(self.svc, self.connect, pin=self.pin, principal='principal',
                                     seat_scopes={'mc': {'personal', 'shared:build'}},
                                     installation_owner_bindings={'bind-principal'})
        self.app = create_app(self.svc, owner_key=KEY, owner_env='test', owner_subject='owner:1',
                              spend=Spend(), owner_controls=self.adapter)
        self.http = OwnerClient(self.app.test_client())

    def post(self, body, path='/v1/owner-controls', token='tok-principal', raw=None):
        return self.http.post(path, data=raw if raw is not None else json.dumps(body),
                             headers={**bearer(token), 'Content-Type': 'application/json'})

    def command(self, kind='task', target=None, scope='personal'):
        query = dict(target=dict(kind=kind, id=target or self.tid), data_scope=scope)
        response = self.post(query, '/v1/owner-controls/preview')
        self.assertEqual(response.status_code, 200, response.json)
        return dict(query, request_id=str(uuid4()), action='stop',
                    expected_version=response.json['expected_version'], target_version=response.json['target_version'])

    def test_stop_replay_resume_and_execution_control(self):
        body = self.command(); first = self.post(body)
        self.assertEqual(first.status_code, 200, first.json)
        self.assertEqual(self.post(body).json, first.json)
        self.assertEqual(first.json['receipt']['desired'], 'stopped')
        with self.connect() as conn: InstallationAuthority().activate(conn, self.pin)
        with self.connect() as conn:
            with self.assertRaisesRegex(ActionContractError, 'scoped_control_stopped'):
                ScopedControls().check(conn, self.pin, ExecutionScope('principal', self.tid, 'mc'))
        resume = self.command(); resume['action'] = 'resume'
        self.assertEqual(self.post(resume).json['receipt']['desired'], 'enabled')
        with self.connect() as conn: ScopedControls().check(conn, self.pin, ExecutionScope('principal', self.tid, 'mc'))
        self.assertEqual(self.post(body).json, first.json)  # replay never re-stops

    def test_changed_bytes_or_action_uuid_refused(self):
        body = self.command(); self.assertEqual(self.post(body).status_code, 200)
        for raw in (json.dumps(body, indent=2), json.dumps(dict(body, action='resume'))):
            r = self.post(body, raw=raw)
            self.assertEqual(r.status_code, 422)
            self.assertEqual(r.json['error'], 'scoped_control_request_reused')

    def test_stale_control_and_target_versions(self):
        first = self.command(); second = self.command()
        self.assertEqual(self.post(first).status_code, 200)
        self.assertEqual(self.post(second).json['error'], 'scoped_control_version_changed')
        fresh = self.command(); fresh['target_version'] = 'wrong'
        self.assertEqual(self.post(fresh).json['error'], 'owner_control_target_changed')

    def test_owner_only_signed_nonce_and_wrong_subject(self):
        body = self.command(); raw = json.dumps(body).encode()
        for token in ('tok-mc', 'tok-peer', 'tok-expired'):
            self.assertIn(self.post(body, token=token).status_code, (401, 422))
        headers = {**bearer('tok-principal'), 'Content-Type': 'application/json'}
        self.assertEqual(self.app.test_client().post('/v1/owner-controls', data=raw, headers=headers).status_code, 401)
        headers[OWNER_HEADER] = PA.sign(KEY, audience=OWNER_AUDIENCE, subject='owner:1', method='POST',
                                      target='/v1/owner-controls', body=raw, env='test')
        c = self.app.test_client()
        self.assertEqual(c.post('/v1/owner-controls', data=raw, headers=headers).status_code, 200)
        self.assertEqual(c.post('/v1/owner-controls', data=raw, headers=headers).status_code, 401)
        headers[OWNER_HEADER] = PA.sign(KEY, audience=OWNER_AUDIENCE, subject='wrong', method='POST',
                                      target='/v1/owner-controls', body=raw, env='test')
        self.assertEqual(c.post('/v1/owner-controls', data=raw, headers=headers).status_code, 401)

    def test_scope_actor_and_unknown_targets_refused(self):
        body = self.command()
        for value in (dict(body, actor='principal'), dict(body, data_scope='professional'),
                      dict(body, target={'kind':'task','id':'../escape'})):
            self.assertEqual(self.post(value).status_code, 422)

    def test_seat_requires_config_and_full_coverage(self):
        body = self.command('seat', 'mc'); self.assertEqual(self.post(body).status_code, 200)
        self.adapter.seat_scopes.clear()
        body['request_id'] = str(uuid4())
        self.assertEqual(self.post(body).json['error'], 'owner_control_forbidden')

    def test_installation_requires_separate_authority(self):
        body = self.command('installation', self.pin.installation, 'installation')
        self.assertEqual(self.post(body).status_code, 200)
        self.adapter.installation_owners = frozenset()
        body['request_id'] = str(uuid4())
        self.assertEqual(self.post(body).json['error'], 'owner_control_forbidden')

    def test_quarantined_stop_allowed_stale_epoch_refused(self):
        body = self.command(); self.assertEqual(self.post(body).status_code, 200)
        with self.connect() as conn:
            InstallationAuthority().rotate(conn, self.pin, EpochPin(self.pin.installation, 'dev', str(uuid4())))
        self.assertEqual(self.post(body).json['error'], 'installation_epoch_stale')

    def test_database_down_never_recorded(self):
        body = self.command()
        with patch.object(self.adapter, 'connect', side_effect=psycopg2.OperationalError('synthetic')):
            r = self.post(body)
        self.assertEqual(r.status_code, 503)
        self.assertNotIn('receipt', r.json)
        self.assertEqual(self.post(body).status_code, 200)

    def test_default_route_disabled(self):
        app = create_app(self.svc, owner_key=KEY, owner_env='test', owner_subject='owner:1', spend=Spend())
        c = OwnerClient(app.test_client())
        r = c.post('/v1/owner-controls', data='{}', headers={**bearer('tok-principal'), 'Content-Type':'application/json'})
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json['error'], 'owner_controls_disabled')

    def test_concurrent_same_request_one_receipt(self):
        body = self.command(); raw = json.dumps(body).encode()
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.adapter.command('tok-principal', body, raw), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]['receipt']['version'], 1)

    def test_owner_expires_after_installation_wait_rolls_back(self):
        body = self.command(); entered = threading.Event(); release = threading.Event()
        original = InstallationAuthority.check
        def blocked(authority, conn, pin, **kw):
            original(authority, conn, pin, **kw); entered.set(); self.assertTrue(release.wait(3))
        with patch.object(InstallationAuthority, 'check', blocked), ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.adapter.command, 'tok-principal', body, json.dumps(body).encode())
            self.assertTrue(entered.wait(3))
            registry = self.svc.bindings._by_hash
            key = next(k for k,b in registry.items() if b.binding_id == 'bind-principal')
            registry[key] = replace(registry[key], revoked_at='2026-01-01T00:00:00Z')
            release.set()
            with self.assertRaisesRegex(ActionContractError, 'owner_control_forbidden'): result.result(3)
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute('SELECT count(*) FROM guild.mc_scoped_control_requests WHERE installation=%s', (self.pin.installation,))
            self.assertEqual(cur.fetchone()[0], 0)

    def test_client_lost_response_explicit_exact_replay(self):
        body = self.command(); outer = self
        class Response:
            def __init__(self, r): self.status_code=r.status_code; self.r=r
            def json(self): return self.r.json
        class Session:
            trust_env = True
            lose = True
            def request(self, method, url, **kw):
                r = outer.app.test_client().post('/v1/owner-controls', data=kw['data'], headers=kw['headers'])
                if self.lose:
                    self.lose = False; raise requests.ConnectionError('synthetic lost response')
                return Response(r)
        def signer(method, path, raw):
            return {OWNER_HEADER: PA.sign(KEY, audience=OWNER_AUDIENCE, subject='owner:1', method=method, target=path, body=raw, env='test')}
        client = TaskClient('http://synthetic.invalid', 'tok-principal', session=Session(), signer=signer)
        with self.assertRaises(TaskServiceUnavailable): client.owner_control(body)
        self.assertEqual(client.owner_control(body)['receipt']['version'], 1)

    def test_exact_replay_survives_changed_topology(self):
        body = self.command('seat', 'mc'); first = self.post(body)
        self.assertEqual(first.status_code, 200)
        # Current canonical lookup is deliberately unavailable: receipt recovery
        # must use the existing exact owner/request digest, never re-authorize a write.
        with patch.object(self.adapter, '_version', side_effect=ActionContractError('owner_control_forbidden')):
            self.assertEqual(self.post(body).json, first.json)
            fresh = dict(body, request_id=str(uuid4()))
            self.assertEqual(self.post(fresh).json['error'], 'owner_control_forbidden')
            changed = dict(body, action='resume')
            self.assertEqual(self.post(changed).json['error'], 'scoped_control_request_reused')

    def assign(self, role, seat):
        task = self.svc.get('task', self.tid, 'tok-principal')
        self.flow.ok(fixture.syn.cmd('task.assign', 'task', self.tid,
                     dict(role=role, seat=seat, reason='synthetic handover'), expected=task['revision']), 'tok-principal')

    def test_assignment_changes_target_and_old_receipt_survives(self):
        body = self.command('seat', 'mc'); first = self.post(body)
        stale = self.command()
        self.assign('lead', 'cos'); self.assign('holder', 'cos')
        self.assertEqual(self.post(body).json, first.json)
        self.assertEqual(self.post(stale).json['error'], 'owner_control_target_changed')
        fresh = dict(body, request_id=str(uuid4()))
        self.assertEqual(self.post(fresh).json['error'], 'owner_control_forbidden')

    def test_subtree_version_includes_new_child_and_parent_assignment(self):
        stale = self.command('subtree')
        task = self.svc.get('task', self.tid, 'tok-principal')
        self.flow.ok(fixture.syn.cmd('task.delegate', 'task', self.tid,
            dict(child_task_id='TK-owner-child', holder='worker-a', outcome='synthetic research',
                 done_when='synthetic evidence', return_window=None, fence_generation=task['fence_generation']),
            expected=task['revision']), 'tok-mc')
        self.assertEqual(self.post(stale).json['error'], 'owner_control_target_changed')
        body = self.command('subtree'); self.assertEqual(self.post(body).status_code, 200)
        with self.connect() as conn: InstallationAuthority().activate(conn, self.pin)
        with self.connect() as conn:
            with self.assertRaisesRegex(ActionContractError, 'scoped_control_stopped'):
                ScopedControls().check(conn, self.pin, ExecutionScope('principal', 'TK-owner-child', 'worker-a', (self.tid,)))
        child = self.command('task', 'TK-owner-child')
        self.assign('lead', 'cos')
        self.assertEqual(self.post(child).json['error'], 'owner_control_target_changed')

    def test_installation_lock_orders_commit_and_execution(self):
        body = self.command(); raw = json.dumps(body).encode()
        with self.connect() as conn: InstallationAuthority().activate(conn, self.pin)
        blocker = self.connect(); entered = threading.Event()
        try:
            InstallationAuthority().check(blocker, self.pin, execute=True)
            original = self.adapter.connect
            def connect(): entered.set(); return original()
            with patch.object(self.adapter, 'connect', connect), ThreadPoolExecutor(1) as pool:
                future = pool.submit(self.adapter.command, 'tok-principal', body, raw)
                self.assertTrue(entered.wait(3)); self.assertFalse(future.done())
                # Existing admitted transaction can finish; command commits only after it.
                blocker.commit()
                self.assertEqual(future.result(3)['answer'], 'recorded')
            with self.connect() as conn:
                with self.assertRaisesRegex(ActionContractError, 'scoped_control_stopped'):
                    ScopedControls().check(conn, self.pin, ExecutionScope('principal', self.tid, 'mc'))
        finally: blocker.close()

    def test_commit_error_never_recorded_and_exact_retry_recovers(self):
        body = self.command(); original = self.adapter.connect
        class LostCommit:
            def __init__(self): self.conn = original()
            def __getattr__(self, key): return getattr(self.conn, key)
            def __enter__(self): self.conn.__enter__(); return self
            def __exit__(self, *args):
                self.conn.__exit__(*args)
                if args[0] is None: raise psycopg2.OperationalError('synthetic commit response lost')
        with patch.object(self.adapter, 'connect', LostCommit):
            self.assertEqual(self.post(body).status_code, 503)
        r = self.post(body)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json['receipt']['version'], 1)

    def test_seat_scope_coverage_requires_write_not_only_read(self):
        body = self.command('seat', 'mc')
        registry = self.svc.bindings._by_hash
        key = next(k for k,b in registry.items() if b.binding_id == 'bind-principal')
        registry[key] = replace(registry[key], scopes=frozenset({'personal'}))
        self.assertEqual(self.post(body).json['error'], 'owner_control_forbidden')

    def test_client_mismatched_receipt_is_uncertain(self):
        body = self.command()
        class Response:
            status_code = 200
            def json(self): return {'answer':'recorded', 'receipt':{'request_id':str(uuid4())}}
        client = TaskClient('http://synthetic.invalid', 'tok-principal')
        with patch.object(client, '_call', return_value=Response()):
            with self.assertRaises(TaskServiceUnavailable): client.owner_control(body)

    def test_simultaneous_new_commands_same_version_one_wins(self):
        first = self.command(); second = self.command()
        def attempt(body):
            try: return self.adapter.command('tok-principal', body, json.dumps(body).encode())
            except ActionContractError as exc: return str(exc)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(attempt, (first, second)))
        self.assertEqual(sum(isinstance(answer, dict) for answer in answers), 1)
        self.assertIn('scoped_control_version_changed', answers)
