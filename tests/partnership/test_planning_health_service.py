"""Synthetic checks for Planning health diagnostics. No git, docker, or network."""
from __future__ import annotations
import json
import socket
import unittest
from urllib.error import HTTPError, URLError

from services.partnership_tasks import planning_health as ph


class FakeRepo:
    def __init__(self, payload=None, error=None):
        self.payload = payload or {'writer': 'ok', 'reconciliation': 'ok', 'unresolved': 0}
        self.error = error

    def reconcile(self, validate_initiatives=True):
        if self.error is not None:
            raise self.error
        return dict(self.payload)


class FakeTeam:
    def __init__(self, entries):
        self.entries = entries


class FakeResponse:
    def __init__(self, status=200):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def opener_ok(url, timeout=5):
    return FakeResponse(200)


def check(**kwargs):
    kwargs.setdefault('opener', opener_ok)
    kwargs.setdefault('environ', {'PARTNERSHIP_PLANNING_CONFIG': 'cfg', 'PARTNERSHIP_ENVIRONMENT': 'dev'})
    kwargs.setdefault('team_from_config', lambda path, env: None)
    return ph.check(**kwargs)


class ClassifyTests(unittest.TestCase):
    def test_known_receipt_constant(self):
        self.assertEqual(ph.classify(RuntimeError('planning_receipt_missing')),
                         ('receipt', 'receipt_missing'))

    def test_known_catalog_constant(self):
        self.assertEqual(ph.classify(ValueError('planning_metadata_invalid')),
                         ('catalog', 'metadata_invalid'))

    def test_known_verification_constant(self):
        self.assertEqual(ph.classify(RuntimeError('planning_private_destination_unverified')),
                         ('repository_verification', 'destination_unverified'))

    def test_known_refresh_constant(self):
        self.assertEqual(ph.classify(RuntimeError('planning_git_failed')),
                         ('refresh', 'git_failed'))

    def test_timeout_types(self):
        self.assertEqual(ph.classify(TimeoutError()), ('timeout', 'timeout'))
        self.assertEqual(ph.classify(socket.timeout()), ('timeout', 'timeout'))
        self.assertEqual(ph.classify(URLError('timed out')), ('timeout', 'timeout'))

    def test_unknown_exception_is_generic_and_redacted(self):
        stage, reason = ph.classify(RuntimeError('token=ghp_secret /etc/passwd host.internal'))
        self.assertIsNone(stage)
        self.assertEqual(reason, 'check_failed')

    def test_force_stage_team_keeps_timeout(self):
        self.assertEqual(ph.classify(TimeoutError(), force_stage='team'), ('timeout', 'timeout'))
        self.assertEqual(ph.classify(RuntimeError('planning_git_failed'), force_stage='team'),
                         ('team', 'git_failed'))


class CheckTests(unittest.TestCase):
    def test_not_configured(self):
        result = check(studio_from_config=lambda path, env: None)
        self.assertEqual(result['code'], 'not_configured')
        self.assertEqual(result['stage'], 'configuration')
        self.assertEqual(result['reason'], 'not_configured')
        self.assertEqual(result['writer'], 'failed')

    def test_success_keeps_checked_and_omits_stage(self):
        result = check(studio_from_config=lambda path, env: FakeRepo())
        self.assertEqual(result['code'], 'checked')
        self.assertEqual(result['writer'], 'ok')
        self.assertEqual(result['reconciliation'], 'ok')
        self.assertNotIn('stage', result)
        self.assertEqual(result['unresolved'], 0)

    def test_receipt_exception_is_check_failed_with_receipt_stage(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(
            error=RuntimeError('planning_receipt_invalid')))
        self.assertEqual(result['code'], 'check_failed')
        self.assertEqual(result['stage'], 'receipt')
        self.assertEqual(result['reason'], 'receipt_invalid')
        self.assertEqual(result['writer'], 'failed')
        self.assertEqual(result['reconciliation'], 'failed')

    def test_catalog_exception(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(
            error=ValueError('planning_duplicate_canonical_id')))
        self.assertEqual((result['code'], result['stage'], result['reason']),
                         ('check_failed', 'catalog', 'duplicate_canonical_id'))

    def test_refresh_exception(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(
            error=RuntimeError('planning_head_invalid')))
        self.assertEqual(result['stage'], 'refresh')
        self.assertEqual(result['reason'], 'head_invalid')

    def test_configuration_oserror_does_not_leak_path(self):
        def boom(path, env):
            raise FileNotFoundError('/secret/token.file')
        result = check(studio_from_config=boom)
        dumped = json.dumps(result)
        self.assertNotIn('/secret', dumped)
        self.assertNotIn('token.file', dumped)
        self.assertEqual(result['code'], 'check_failed')
        self.assertEqual(result['stage'], 'configuration')
        self.assertEqual(result['reason'], 'invalid_configuration')

    def test_unknown_exception_redacts_payload(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(
            error=RuntimeError('https://github.com/acme/private.git ghp_live_token')))
        dumped = json.dumps(result)
        self.assertNotIn('github.com', dumped)
        self.assertNotIn('ghp_live_token', dumped)
        self.assertNotIn('acme', dumped)
        self.assertEqual(result['code'], 'check_failed')
        self.assertNotIn('stage', result)
        self.assertEqual(result['reason'], 'check_failed')

    def test_team_exception_uses_team_stage(self):
        repo = FakeRepo()
        def team_cfg(path, env):
            raise ValueError('invalid team repository configuration')
        result = check(studio_from_config=lambda path, env: repo, team_from_config=team_cfg)
        self.assertEqual(result['stage'], 'team')
        self.assertEqual(result['reason'], 'invalid_configuration')
        self.assertEqual(result['code'], 'check_failed')

    def test_team_unresolved_keeps_checked(self):
        team = FakeTeam({'docs': {'transport': FakeRepo(
            {'writer': 'failed', 'reconciliation': 'ok', 'unresolved': 1})}})
        result = check(studio_from_config=lambda path, env: FakeRepo(),
                       team_from_config=lambda path, env: team)
        self.assertEqual(result['code'], 'checked')
        self.assertEqual(result['writer'], 'failed')
        self.assertEqual(result['stage'], 'team')
        self.assertEqual(result['reason'], 'team_unresolved')

    def test_health_non_200_keeps_checked(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(),
                       opener=lambda url, timeout=5: FakeResponse(503))
        self.assertEqual(result['code'], 'checked')
        self.assertEqual(result['writer'], 'failed')
        self.assertEqual(result['reconciliation'], 'ok')
        self.assertEqual(result['stage'], 'health')
        self.assertEqual(result['reason'], 'health_failed')

    def test_health_http_error_keeps_checked(self):
        def bad(url, timeout=5):
            raise HTTPError(url, 503, 'unavailable', hdrs={}, fp=None)
        result = check(studio_from_config=lambda path, env: FakeRepo(), opener=bad)
        self.assertEqual(result['code'], 'checked')
        self.assertEqual(result['writer'], 'failed')
        self.assertEqual(result['reconciliation'], 'ok')
        self.assertEqual(result['stage'], 'health')
        self.assertEqual(result['reason'], 'health_failed')

    def test_health_timeout_preserves_reconciliation(self):
        def boom(url, timeout=5):
            raise TimeoutError()
        result = check(studio_from_config=lambda path, env: FakeRepo(), opener=boom)
        self.assertEqual(result['code'], 'check_failed')
        self.assertEqual(result['stage'], 'timeout')
        self.assertEqual(result['writer'], 'failed')
        self.assertEqual(result['reconciliation'], 'ok')

    def test_health_connection_error(self):
        def boom(url, timeout=5):
            raise URLError(ConnectionRefusedError())
        result = check(studio_from_config=lambda path, env: FakeRepo(), opener=boom)
        self.assertEqual(result['stage'], 'health')
        self.assertEqual(result['reason'], 'health_unreachable')
        self.assertEqual(result['code'], 'check_failed')

    def test_port_invalid(self):
        result = check(studio_from_config=lambda path, env: FakeRepo(),
                       environ={'PARTNERSHIP_PLANNING_CONFIG': 'cfg', 'PARTNERSHIP_PORT': '0'})
        self.assertEqual(result['stage'], 'health')
        self.assertEqual(result['reason'], 'port_invalid')
        self.assertEqual(result['code'], 'check_failed')

    def test_emit_drops_arbitrary_stage_reason(self):
        out = ph.emit('ok', 'ok', 'checked', stage='/etc/passwd', reason='ghp_secret')
        self.assertNotIn('stage', out)
        self.assertNotIn('reason', out)
        self.assertEqual(set(out), {'writer', 'reconciliation', 'code'})

    def test_reconcile_payload_extra_keys_are_not_emitted(self):
        repo = FakeRepo({'writer': 'ok', 'reconciliation': 'ok', 'unresolved': 0,
                         'stderr': 'remote: https://github.com/acme/private',
                         'token_file': '/run/secrets/github'})
        result = check(studio_from_config=lambda path, env: repo)
        dumped = json.dumps(result)
        self.assertNotIn('github.com', dumped)
        self.assertNotIn('token_file', dumped)
        self.assertNotIn('/run/secrets', dumped)
        self.assertEqual(result['code'], 'checked')


if __name__ == '__main__':
    unittest.main()
