"""Native disposable PG only. Run through host heavy_job.py; no live DSN input."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--postgres-bin', required=True, type=Path)
    args = parser.parse_args()
    binaries = args.postgres_bin.resolve(strict=True)
    repo = Path(__file__).resolve().parents[2]
    evidence = repo / '_working/lane-evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='publisher-pg-', dir='/private/tmp'))
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'en_US.UTF-8', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1',
           'PYTHONDONTWRITEBYTECODE': '1', 'DISABLE_TELEGRAM_POLL': '1', 'HOME': str(root / 'home')}
    (root / 'home').mkdir()
    stopped = False
    initialized = False
    data, sock = root / 'data', root / 'socket'
    sock.mkdir(mode=0o700)
    def run(name, *argv, check=True):
        result = subprocess.run([str(binaries / name), *map(str, argv)], env=env,
                                capture_output=True, text=True, timeout=30)
        if check and result.returncode:
            raise RuntimeError(f'{name} failed: {result.stderr[-2000:]}')
        return result
    try:
        print(run('postgres', '--version').stdout.strip(), flush=True)
        run('initdb', '-D', data, '-U', 'mc_fixture', '--auth-local=trust',
            '--auth-host=reject', '--no-locale', '--encoding=UTF8')
        initialized = True
        try:
            run('pg_ctl', '-D', data, '-l', root / 'server.log', '-o',
                f"-k {sock} -c listen_addresses='' -c unix_socket_permissions=0700 "
                '-c shared_buffers=16MB -c max_connections=16 -c fsync=on', '-w', 'start')
            run('createdb', '-h', sock, '-U', 'mc_fixture', 'mc12_test_publisher')
            env['MC_BINDING_TEST_DSN'] = f'host={sock} user=mc_fixture dbname=mc12_test_publisher'
            with (evidence / 'tests.log').open('w') as log:
                result = subprocess.run([sys.executable, '-m', 'pytest', '-q', '-ra', '-p', 'no:cacheprovider',
                    '--junitxml=' + str(evidence / 'tests.xml'), 'tests/agent_publisher',
                    'tests/minimoi_actions/test_receipts_postgres.py',
                    'tests/minimoi_actions/test_grants_postgres.py'], cwd=repo, env=env,
                    stdout=log, stderr=subprocess.STDOUT, timeout=180)
            print((evidence / 'tests.log').read_text()[-16000:], flush=True)
            return result.returncode
        finally:
            run('pg_ctl', '-D', data, '-m', 'fast', '-w', 'stop', check=False)
            stopped = run('pg_ctl', '-D', data, 'status', check=False).returncode == 3
            if not stopped:
                raise RuntimeError(f'fixture shutdown unconfirmed; retained {root}')
    finally:
        if stopped or not initialized:
            shutil.rmtree(root)
            print('Disposable PostgreSQL stopped; temporary cluster removed.', flush=True)


if __name__ == '__main__':
    raise SystemExit(main())
