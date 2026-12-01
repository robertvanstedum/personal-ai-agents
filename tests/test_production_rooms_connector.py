from pathlib import Path
import json
import plistlib
import tempfile
from unittest.mock import patch
import pytest
from scripts.rooms import production_connector as pc


def config(tmp):
    return {'root': str(tmp / 'production'), 'release': str(Path(pc.REPO).resolve()),
            'python': '/usr/bin/python3', 'jobs_root': str(tmp / 'jobs'),
            'agents': {a: {'binary': '/usr/bin/true', 'sha256': 'a' * 64} for a in pc.AGENTS}}


def test_production_preparation_does_not_adopt_existing_state(tmp_path):
    c = config(tmp_path.resolve())
    pc.prepare(c)
    root = Path(c['root'])
    with pytest.raises(FileExistsError):
        pc.prepare(c)
    assert (root / 'config.json').stat().st_mode & 0o777 == 0o600
    assert root.stat().st_mode & 0o777 == 0o700
    docs = [plistlib.loads(p.read_bytes()) for p in (root / 'plists').glob('*.plist')]
    assert len(docs) == 5
    assert len({d['Label'] for d in docs}) == 5
    assert all(d['Label'].startswith('ai.minimoi.production.rooms.') for d in docs)
    for d in docs:
        if d['Label'].endswith('.connector'):
            env = d['EnvironmentVariables']
            assert env['ROOMS_RECORDS_PROFILE'] == 'production'
            assert env['RECORDS_URL'] == 'https://minimoi.ai/internal/records'
            assert env['ROOMS_MANAGED_LEDGER'] == str(root / 'ledger')
            assert env['ROOMS_CONNECTOR_SECRETS'] != env['ROOMS_CONNECTOR_STATE']
            assert not any('token' in k.lower() for k in env)


@pytest.mark.parametrize('bad', ['/tmp/minimoi-staging/production', '/tmp/../production', 'relative'])
def test_dev_or_ambiguous_root_is_refused(tmp_path, bad):
    c = config(tmp_path.resolve()); c['root'] = bad
    with pytest.raises(ValueError):
        pc.validate(c)


def test_managers_have_fresh_identity_and_pinned_binaries(tmp_path):
    c = config(tmp_path.resolve()); pc.prepare(c)
    first = pc.manager_args(c, 'claude-code')
    assert first == pc.manager_args(c, 'claude-code')
    assert '--claude-bin-sha256' in first
    assert str(Path(c['root']) / 'ledger') in first
    with patch('core.agent_requests.connection.read_identity', return_value={}):
        with pytest.raises(ValueError, match='initialization_required'):
            pc.manager_args(c, 'codex')
        assert '--create' in pc.manager_args(c, 'codex', initialize=True)
    with patch('core.agent_requests.connection.read_identity', return_value={'session_id': 'existing'}):
        resumed = pc.manager_args(c, 'codex')
        assert '--create' not in resumed
        assert '--codex-bin-sha256' in resumed


def test_stopped_connector_reports_failed_even_when_session_is_ready(tmp_path):
    c = config(tmp_path.resolve()); pc.prepare(c)
    class Result:
        returncode = 0
        stdout = 'state = running'
    def launch(args, **kwargs):
        r = Result()
        if args[-1].endswith('.claude-code.connector'):
            r.returncode = 113; r.stdout = ''
        return r
    with patch.object(pc, 'records_check', return_value='ok'), patch.object(pc.subprocess, 'run', side_effect=launch), patch('services.rooms_connector.managed_runner.ManagedRunner.ready', return_value=True):
        pc.monitor(c)
    states = {a: json.loads((Path(c['jobs_root']) / ('rooms-production-' + a + '.json')).read_text()) for a in pc.AGENTS}
    assert states['claude-code']['state'] == 'failed'
    assert states['claude-code']['results']['connector'] == 'stopped'
    assert states['codex']['state'] == 'ok'


def test_monitor_refuses_unreachable_records_and_preserves_last_success(tmp_path):
    c = config(tmp_path.resolve()); pc.prepare(c)
    from types import SimpleNamespace
    with patch.object(pc.subprocess, 'run', return_value=SimpleNamespace(returncode=0, stdout='state = running')), patch('services.rooms_connector.managed_runner.ManagedRunner.ready', return_value=True):
        with patch.object(pc, 'records_check', return_value='ok'):
            pc.monitor(c)
        path = Path(c['jobs_root']) / 'rooms-production-codex.json'
        previous = json.loads(path.read_text())['last_success_at']
        with patch.object(pc, 'records_check', return_value='refused'):
            pc.monitor(c)
        current = json.loads(path.read_text())
        assert current['state'] == 'failed'
        assert current['last_success_at'] == previous


@pytest.mark.parametrize('status,body,expected', [(200, b'{"teammates":["codex"]}', 'ok'), (200, b'{"teammates":["claude-code"]}', 'refused'), (200, b'{}', 'refused'), (401, b'{}', 'refused'), (200, b'not json', 'unavailable')])
def test_probe_checks_authenticated_agent(tmp_path, status, body, expected):
    c = config(tmp_path.resolve())
    with patch('services.rooms_worker.clients.Records.get_bytes', return_value=(status, body)):
        assert pc.probe_records(c, 'codex') == expected


def test_probe_has_hard_deadline_and_no_credential_arguments(tmp_path):
    c = config(tmp_path.resolve())
    with patch.object(pc.subprocess, 'run', side_effect=pc.subprocess.TimeoutExpired('probe', 8)) as run:
        assert pc.records_check(c, 'codex') == 'unavailable'
    args, kw = run.call_args
    assert kw['timeout'] == 8
    assert not any('.token' in a for a in args[0])


def test_venv_executable_symlink_allowed_but_state_symlink_refused(tmp_path):
    c = config(tmp_path.resolve())
    exe = tmp_path / 'python'; exe.symlink_to('/usr/bin/python3')
    c['python'] = str(exe)
    pc.validate(c)
    state = tmp_path / 'state-link'; state.symlink_to(tmp_path / 'elsewhere')
    c['root'] = str(state)
    with pytest.raises(ValueError):
        pc.validate(c)


def test_only_content_free_job_status_can_use_existing_mac_watchdog_root(tmp_path):
    c = config(tmp_path.resolve())
    c['jobs_root'] = str(tmp_path.resolve() / 'minimoi-staging/data/jobs')
    pc.validate(c)
    env = pc.environment(c, 'codex')
    assert all('minimoi-staging' not in value for value in env.values())
    for key in ('root', 'release'):
        changed = dict(c, **{key: str(tmp_path.resolve() / 'minimoi-staging/production')})
        with pytest.raises(ValueError):
            pc.validate(changed)
