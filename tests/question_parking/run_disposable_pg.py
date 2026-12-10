"""Run pytest paths against a throwaway native PostgreSQL 16 (local dev only).

    venv/bin/python tests/question_parking/run_disposable_pg.py [--log FILE] [pytest args...]

Starts a private cluster on a Unix socket under /private/tmp, exports
MC_BINDING_TEST_DSN, runs pytest from this worktree, then stops the server and
removes the directory. Shutdown is confirmed before removal; the exit code is
pytest's. Never points at a shared or deployed database.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

WORKTREE = Path(__file__).resolve().parents[2]
BINS = Path(os.environ.get('PG_BINS', '/opt/homebrew/opt/postgresql@16/bin'))


def main(argv):
    log = None
    if argv[:1] == ['--log']:
        log, argv = Path(argv[1]), argv[2:]
    env = {'PATH': os.environ['PATH'], 'HOME': os.environ.get('HOME', ''), 'LANG': 'en_US.UTF-8',
           'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'DISABLE_TELEGRAM_POLL': '1',
           'PYTHONPATH': os.pathsep.join(str(WORKTREE / p) for p in
                                         ('', 'tests/minimoi_actions', 'tests/mc_delegation_dispatcher',
                                          'tests/agent_executor_operator'))}
    root = Path(tempfile.mkdtemp(prefix='init0024-pg-', dir='/private/tmp'))
    stopped = False
    code = 1
    try:
        data, sock = root / 'data', root / 'sock'
        sock.mkdir(mode=0o700)

        def pg(name, *args, check=True):
            r = subprocess.run([str(BINS / name), *map(str, args)], env=env, capture_output=True, text=True, timeout=60)
            if check and r.returncode:
                raise RuntimeError(r.stderr[-2000:])
            return r

        pg('initdb', '-D', data, '-U', 'mc_fixture', '--auth-local=trust', '--auth-host=reject', '--no-locale',
           '--encoding=UTF8')
        try:
            pg('pg_ctl', '-D', data, '-l', root / 'server.log', '-o',
               f"-k {sock} -c listen_addresses='' -c unix_socket_permissions=0700 -c shared_buffers=16MB "
               "-c max_connections=40 -c fsync=on", '-w', 'start')
            pg('createdb', '-h', sock, '-U', 'mc_fixture', 'mc12_test_question')
            env['MC_BINDING_TEST_DSN'] = f'host={sock} user=mc_fixture dbname=mc12_test_question'
            cmd = [sys.executable, '-m', 'pytest', '-q', '-ra', '-p', 'no:cacheprovider', *argv]
            out = open(log, 'w') if log else None
            try:
                code = subprocess.run(cmd, cwd=WORKTREE, env=env, stdout=out, stderr=subprocess.STDOUT,
                                      timeout=1800).returncode
            finally:
                if out:
                    out.close()
        finally:
            pg('pg_ctl', '-D', data, '-m', 'fast', '-w', 'stop', check=False)
            stopped = pg('pg_ctl', '-D', data, 'status', check=False).returncode == 3
            if not stopped:
                raise RuntimeError('PG shutdown unconfirmed: ' + str(root))
    finally:
        if stopped:
            shutil.rmtree(root)
    return code


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
