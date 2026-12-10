"""Run a real native PG16 synthetic recovery drill; no live DSN option exists.

On the shared Mac invoke through _working/tools/heavy_job.py. Reuses the current
Python environment and preinstalled PG binaries. Downloads/installs nothing.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile


def shutdown_clusters(root, attempted, pg):
    results = {}
    for label in reversed(attempted):
        item = {'stopped': False}
        try:
            pg('pg_ctl','-D',root/(label+'-data'),'-m','fast','-w','stop',check=False)
        except Exception:
            item['stop_error'] = 'shutdown_command_failed'
        try:
            item['stopped'] = pg('pg_ctl','-D',root/(label+'-data'),'status',check=False).returncode == 3
        except Exception:
            item['status_error'] = 'shutdown_status_unavailable'
        results[label] = item
    return results


def interrupt(*_):
    raise InterruptedError('fixture_interrupted')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--postgres-bin', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    binaries = args.postgres_bin.resolve(strict=True)
    for name in ('postgres','initdb','pg_ctl','createdb','pg_dump','pg_restore'):
        if not os.access(binaries/name, os.X_OK):
            parser.error('missing installed PostgreSQL executable: '+name)
    repo = Path(__file__).resolve().parents[2]
    evidence = args.evidence.resolve()
    evidence.mkdir(parents=True, mode=0o700, exist_ok=False)
    root = Path(tempfile.mkdtemp(prefix='mm-recovery-',dir='/private/tmp'))
    environment = {'PATH':f'{binaries}:/usr/bin:/bin','LANG':'en_US.UTF-8','HOME':str(root/'home'),
                   'PYTHONDONTWRITEBYTECODE':'1','PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1',
                   'PIP_NO_INDEX':'1','PIP_CONFIG_FILE':'/dev/null','PIP_DISABLE_PIP_VERSION_CHECK':'1'}
    (root/'home').mkdir()
    report = {'started_at':datetime.now(timezone.utc).isoformat(),'clusters':{},'cleanup':False}
    attempted = []
    previous = signal.signal(signal.SIGTERM,interrupt)
    def pg(name,*argv,check=True):
        result = subprocess.run([str(binaries/name),*map(str,argv)],env=environment,capture_output=True,text=True,timeout=30)
        if check and result.returncode:
            raise RuntimeError(f'fixture {name} failed: {result.stderr[-1500:]}')
        return result
    try:
        report['postgres_version'] = pg('postgres','--version').stdout.strip()
        for label in ('source','restore'):
            data,sock = root/(label+'-data'),root/(label+'-socket')
            sock.mkdir(mode=0o700)
            attempted.append(label)
            pg('initdb','-D',data,'-U','recovery_fixture','--auth-local=trust','--auth-host=reject','--no-locale','--encoding=UTF8')
            pg('pg_ctl','-D',data,'-l',root/(label+'.log'),'-o',
               f"-k {sock} -c listen_addresses='' -c unix_socket_permissions=0700 -c shared_buffers=16MB -c max_connections=16 -c fsync=on",'-w','start')
            names = ('mm_recovery_source',) if label=='source' else ('mm_recovery_restored','mm_recovery_fresh','mm_recovery_barrier','mm_recovery_barrier_restore')
            for name in names:
                pg('createdb','-h',sock,'-U','recovery_fixture',name)
        environment.update({'RECOVERY_SOURCE_DSN':f'host={root}/source-socket user=recovery_fixture dbname=mm_recovery_source',
            'RECOVERY_RESTORED_DSN':f'host={root}/restore-socket user=recovery_fixture dbname=mm_recovery_restored',
            'RECOVERY_FRESH_DSN':f'host={root}/restore-socket user=recovery_fixture dbname=mm_recovery_fresh',
            'RECOVERY_BIN':str(binaries),'RECOVERY_EVIDENCE':str(evidence)})
        with (evidence/'tests.log').open('w') as log:
            tested = subprocess.run([sys.executable,'-B','-m','pytest','-q','-ra','-p','no:cacheprovider',
                'tests/agent_framework_recovery','--junitxml='+str(evidence/'tests.xml')],cwd=repo,env=environment,
                stdout=log,stderr=subprocess.STDOUT,timeout=150)
        report['test_exit_code'] = tested.returncode
        print((evidence/'tests.log').read_text()[-16000:])
        return tested.returncode
    finally:
        # A second TERM must not interrupt the cleanup of the other cluster.
        signal.signal(signal.SIGTERM,signal.SIG_IGN)
        try:
            report['clusters'] = shutdown_clusters(root,attempted,pg)
            safe_remove = all(row['stopped'] for row in report['clusters'].values())
            for label in attempted:
                try:
                    if (root/(label+'.log')).exists():
                        shutil.copyfile(root/(label+'.log'),evidence/(label+'-postgres.log'))
                except OSError:
                    report.setdefault('log_copy_failures',[]).append(label)
            if safe_remove:
                try:
                    shutil.rmtree(root)
                    report['cleanup'] = True
                except OSError:
                    report['retained_fixture'] = str(root)
            else:
                report['retained_fixture'] = str(root)
        finally:
            report['finished_at'] = datetime.now(timezone.utc).isoformat()
            try:
                (evidence/'fixture.json').write_text(json.dumps(report,indent=2)+'\n')
            finally:
                signal.signal(signal.SIGTERM,previous)
        if not report['cleanup']:
            raise RuntimeError('fixture shutdown/removal unconfirmed; data retained')


if __name__ == '__main__':
    raise SystemExit(main())
