#!/usr/bin/env python3
"""Prepare and monitor isolated production Rooms managed connectors.

prepare writes private configuration and plists, never loads a job or provisions
credentials. connection is the pinned manager entry point; monitor writes the
existing jobs status contract. Install only after separate Records provisioning.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import uuid

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
AGENTS = ('claude-code', 'codex')
PREFIX = 'ai.minimoi.production.rooms'


def absolute(value, *, canonical=True, staging_ok=False):
    p = Path(value)
    if not p.is_absolute() or '..' in p.parts or '~' in str(p) or (not staging_ok and 'minimoi-staging' in p.resolve().parts):
        raise ValueError('production_path_required')
    if canonical and p.resolve() != p:
        raise ValueError('canonical_path_required')
    return p


def validate(config):
    root = absolute(config['root'])
    absolute(config['python'], canonical=False)
    absolute(config['release'])
    # The existing Mac watchdog reads one shared status directory. Only fixed
    # health codes go there; credentials, sessions and meeting data stay isolated.
    absolute(config['jobs_root'], staging_ok=True)
    if root == Path.home() or len(root.parts) < 4:
        raise ValueError('dedicated_production_root_required')
    if set(config['agents']) != set(AGENTS):
        raise ValueError('both_agent_configurations_required')
    import re
    for agent, spec in config['agents'].items():
        absolute(spec['binary'], canonical=False)
        if not re.fullmatch('[0-9a-f]{64}', spec['sha256']):
            raise ValueError('binary_pin_required')
    return root


def environment(config, agent):
    root = validate(config)
    return {
        'PYTHONPATH': config['release'],
        'RECORDS_URL': 'https://minimoi.ai/internal/records',
        'ROOMS_RECORDS_PROFILE': 'production', 'ROOMS_RECORDS_PRODUCTION': '1',
        'ROOMS_TEAMMATE': agent,
        'ROOMS_CONNECTOR_SECRETS': str(root / 'secrets' / agent),
        'ROOMS_CONNECTOR_STATE': str(root / 'state' / agent),
        'ROOMS_MANAGED_LEDGER': str(root / 'ledger'),
    }


def manager_args(config, agent, *, initialize=False):
    root = validate(config)
    spec = config['agents'][agent]
    args = [config['python'], str(Path(config['release']) / 'scripts/agent_connection.py'),
            '--root', str(root / 'ledger'), '--agent', agent,
            '--cwd', str(root / 'workspaces' / agent), '--interval', '1']
    if agent == 'claude-code':
        session = (root / 'claude-session-id').read_text().strip()
        uuid.UUID(session)
        args += ['--provider', 'claude-stream', '--session-id', session,
                 '--claude-bin', spec['binary'], '--claude-bin-sha256', spec['sha256'],
                 '--allowed-tools', 'Read,Grep,Glob', '--permission-mode', 'default',
                 '--max-budget-usd', '5']
    else:
        from core.agent_requests.connection import read_identity
        identity = read_identity(str(root / 'ledger'), agent)
        args += ['--provider', 'codex-app-server', '--codex-bin', spec['binary'],
                 '--codex-bin-sha256', spec['sha256'], '--approval-policy', 'on-request',
                 '--sandbox', 'workspace-write']
        if not identity.get('session_id'):
            if not initialize:
                raise ValueError('production_codex_initialization_required')
            args += ['--create']
        elif initialize:
            raise ValueError('production_codex_already_initialized')
    return args + ['run', '--start']


def private_write(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(data)


def prepare(config):
    root = validate(config)
    # A fresh root avoids accidental adoption of Dev sessions, keys or journals.
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    os.chmod(root, 0o700)
    for folder in ('plists', 'logs', 'ledger', 'secrets', 'state', 'workspaces'):
        (root / folder).mkdir(mode=0o700)
    for agent in AGENTS:
        for folder in ('secrets', 'state', 'workspaces'):
            (root / folder / agent).mkdir(mode=0o700)
    private_write(root / 'config.json', json.dumps(config).encode())
    private_write(root / 'claude-session-id', str(uuid.uuid4()).encode())
    script = str(Path(config['release']) / 'scripts/rooms/production_connector.py')
    for agent in AGENTS:
        for kind in ('connector', 'connection'):
            label = f'{PREFIX}.{agent}.{kind}'
            args = ([config['python'], '-m', 'services.rooms_connector.connector'] if kind == 'connector'
                    else [config['python'], script, '--config', str(root / 'config.json'), 'connection', '--agent', agent])
            doc = {'Label': label, 'ProgramArguments': args,
                   'WorkingDirectory': str(root / 'workspaces' / agent),
                   'EnvironmentVariables': environment(config, agent),
                   'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 30,
                   'StandardOutPath': str(root / 'logs' / (agent + '-' + kind + '.log')),
                   'StandardErrorPath': str(root / 'logs' / (agent + '-' + kind + '.log'))}
            private_write(root / 'plists' / (label + '.plist'), plistlib.dumps(doc))
    label = PREFIX + '.monitor'
    private_write(root / 'plists' / (label + '.plist'), plistlib.dumps({
        'Label': label, 'ProgramArguments': [config['python'], script, '--config', str(root / 'config.json'), 'monitor'],
        'StartInterval': 30, 'RunAtLoad': True,
        'StandardOutPath': str(root / 'logs/monitor.log'), 'StandardErrorPath': str(root / 'logs/monitor.log')}))


def probe_records(config, agent):
    from services.rooms_worker.clients import Records, read_secret
    env = environment(config, agent)
    token = 'rooms-connector-mac.token' if agent == 'claude-code' else 'rooms-connector-codex.token'
    try:
        client = Records(env['RECORDS_URL'], lambda: read_secret(Path(env['ROOMS_CONNECTOR_SECRETS']) / token), profile='production')
        status, raw = client.get_bytes('/hosted-teammates', limit=65536)
        data = json.loads(raw) if status == 200 and raw is not None else {}
        return 'ok' if isinstance(data, dict) and data.get('teammates') == [agent] else 'refused'
    except Exception:
        return 'unavailable'


def records_check(config, agent):
    # A process deadline bounds slow-dribble responses as well as socket timeouts.
    argv = [config['python'], str(Path(config['release']) / 'scripts/rooms/production_connector.py'),
            '--config', str(Path(config['root']) / 'config.json'), 'probe', '--agent', agent]
    try:
        result = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8)
        return 'ok' if result.returncode == 0 else 'refused'
    except (OSError, subprocess.TimeoutExpired):
        return 'unavailable'


def monitor(config):
    from core.jobs.status import build, write_status, read_status
    from services.rooms_connector.managed_runner import ManagedRunner
    root = validate(config)
    for agent in AGENTS:
        checks = {}
        for kind in ('connector', 'connection'):
            result = subprocess.run(['launchctl', 'print', f'gui/{os.getuid()}/{PREFIX}.{agent}.{kind}'],
                                    capture_output=True, text=True, timeout=10)
            checks[kind] = 'ok' if result.returncode == 0 and 'state = running' in result.stdout else 'stopped'
        checks['session'] = 'ok' if ManagedRunner(root / 'ledger', agent).ready() else 'unavailable'
        checks['records'] = records_check(config, agent)
        now = datetime.now(timezone.utc)
        ok = all(v == 'ok' for v in checks.values())
        job = 'rooms-production-' + agent
        previous = read_status(config['jobs_root'], job + '.json') or {}
        from core.jobs.status import parse_time
        write_status(config['jobs_root'], job + '.json', build(
            job_id=job, host='mac', run_id=str(uuid.uuid4()), state='ok' if ok else 'failed',
            started_at=now, finished_at=now, exit_code=0 if ok else 1,
            summary='production connector check', results=checks,
            last_success_at=now if ok else parse_time(previous.get('last_success_at'))))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('command', choices=('prepare', 'connection', 'initialize-codex', 'monitor', 'probe'))
    parser.add_argument('--agent', choices=AGENTS)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text())
    validate(config)
    if args.command == 'prepare':
        prepare(config)
    elif args.command == 'probe':
        if not args.agent:
            parser.error('--agent required')
        sys.exit(0 if probe_records(config, args.agent) == 'ok' else 1)
    elif args.command == 'monitor':
        monitor(config)
    else:
        initialize = args.command == 'initialize-codex'
        if initialize:
            args.agent = 'codex'
            # An initialization attempt is explicit and one-shot, never a restart default.
            private_write(Path(config['root']) / 'codex-initialization-attempt', b'owner-authorized initialization\n')
        if not args.agent:
            parser.error('--agent required')
        argv = manager_args(config, args.agent, initialize=initialize)
        os.execv(argv[0], argv)


if __name__ == '__main__':
    main()
