"""Run coordinator tests against a disposable PostgreSQL process, without Docker.

Usage: <venv>/bin/python services/agent_coordinator/tests/run_postgres_fixture.py
       --postgres-bin /absolute/path/to/postgres/bin

Supply trusted, already-installed/unpacked PostgreSQL binaries. This script
downloads/installs nothing. The server has no TCP listener, uses a private Unix
socket and synthetic database, and is stopped before its temporary directory
is removed. No project database, environment file or application is loaded.
On the shared build Mac run this through the existing heavy_job.py lock.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--postgres-bin', required=True, type=Path)
    args = parser.parse_args()
    binaries = args.postgres_bin.resolve(strict=True)
    for name in ('postgres', 'initdb', 'pg_ctl', 'createdb'):
        if not (binaries / name).is_file() or not os.access(binaries / name, os.X_OK):
            parser.error(f'missing executable: {name}')
    repo = Path(__file__).resolve().parents[3]
    evidence = repo / '_working/lane-evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    env = {'PATH': os.environ['PATH'], 'LANG': 'en_US.UTF-8', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'DISABLE_TELEGRAM_POLL': '1'}
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    root = Path(tempfile.mkdtemp(prefix='coordinator-pg-', dir='/private/tmp' if sys.platform == 'darwin' else None))
    env['HOME'] = str(root / 'home')
    (root / 'home').mkdir()
    stopped = False
    report = {"started_at": datetime.now(timezone.utc).isoformat(), "python": sys.version,
              "fixture": "private Unix socket; no TCP; synthetic records only", "cleanup": False}
    try:
        data = root / 'data'
        socket = root / 'socket'
        socket.mkdir(mode=0o700)
        def run(name, *argv, check=True):
            result = subprocess.run([str(binaries / name), *map(str, argv)], env=env,
                                    capture_output=True, text=True, timeout=30)
            if check and result.returncode:
                raise RuntimeError(f'{name} failed: {result.stderr[-2000:]}')
            return result
        report['postgres'] = run('postgres', '--version').stdout.strip()
        print(report['postgres'], flush=True)
        run('initdb', '-D', data, '-U', 'mc_fixture', '--auth-local=trust',
            '--auth-host=reject', '--no-locale', '--encoding=UTF8')
        try:
            # All option values below are constants or private mkdtemp paths.
            options = (f"-k {socket} -c listen_addresses='' -c unix_socket_permissions=0700 "
                       '-c shared_buffers=16MB -c max_connections=16 -c fsync=on')
            run('pg_ctl', '-D', data, '-l', root / 'server.log', '-o', options, '-w', 'start')
            run('createdb', '-h', socket, '-U', 'mc_fixture', 'coordinator_synthetic')
            env['COORDINATOR_TEST_DSN'] = f'host={socket} user=mc_fixture dbname=coordinator_synthetic'
            with open(evidence / 'postgres.log', 'w') as log:
                result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-ra', '-p', 'no:cacheprovider', f'--junitxml={evidence / "postgres.xml"}', 'services/agent_coordinator/tests'], cwd=repo, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=120)
            report['test_exit_code'] = result.returncode
            print(Path(evidence / 'postgres.log').read_text()[-12000:], flush=True)
            return result.returncode
        finally:
            # Also handles a partially successful start; never remove a live
            # server's data directory if shutdown cannot be confirmed.
            run('pg_ctl', '-D', data, '-m', 'fast', '-w', 'stop', check=False)
            stopped = run('pg_ctl', '-D', data, 'status', check=False).returncode == 3
            if not stopped:
                raise RuntimeError(f'fixture shutdown unconfirmed; data retained at {root}')
    finally:
        if stopped:
            shutil.rmtree(root)
            report['cleanup'] = True
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        (evidence / 'fixture.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
