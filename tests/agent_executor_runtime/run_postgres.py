"""Disposable Unix-only PostgreSQL tests. Use shared heavy_job.py guard."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--postgres-bin',required=True,type=Path);args=parser.parse_args()
    binaries=args.postgres_bin.resolve(strict=True)
    for name in ('postgres','initdb','pg_ctl','createdb'):
        if not (binaries/name).is_file():raise RuntimeError('existing fixture binary missing')
    repo=Path(__file__).resolve().parents[2];evidence=repo/'tests/agent_executor_runtime/evidence'
    root=Path(tempfile.mkdtemp(prefix='init0024-runtime-pg-',dir='/private/tmp' if sys.platform=='darwin' else None))
    env={'PATH':os.environ['PATH'],'LANG':'en_US.UTF-8','PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1',
         'PYTHONDONTWRITEBYTECODE':'1','DISABLE_TELEGRAM_POLL':'1'}
    started=False;stopped=False
    def run(name,*args,check=True):
        result=subprocess.run([str(binaries/name),*map(str,args)],env=env,capture_output=True,text=True,timeout=30)
        if check and result.returncode:raise RuntimeError(name+' failed: '+result.stderr[-1500:])
        return result
    try:
        data=root/'data';socket=root/'socket';socket.mkdir(mode=0o700)
        run('initdb','-D',data,'-U','mc_fixture','--auth-local=trust','--auth-host=reject','--no-locale','--encoding=UTF8')
        started=True
        run('pg_ctl','-D',data,'-l',root/'server.log','-o',
            f"-k {socket} -c listen_addresses='' -c unix_socket_permissions=0700 -c shared_buffers=16MB -c max_connections=16 -c fsync=on",'-w','start')
        run('createdb','-h',socket,'-U','mc_fixture','mc12_test_runtime')
        env['MC_BINDING_TEST_DSN']=f'host={socket} user=mc_fixture dbname=mc12_test_runtime'
        with (evidence/'postgres.log').open('w') as log:
            result=subprocess.run([sys.executable,'-m','pytest','-vv','-ra','-p','no:cacheprovider',
                '--junitxml='+str(evidence/'postgres.xml'),'tests/agent_executor_runtime/test_authority_postgres.py',
                'tests/agent_executor_runtime/test_review_launch_postgres.py','tests/agent_executor_runtime/test_reviewer_install_postgres.py',
                'tests/agent_executor_runtime/test_admissions_postgres.py','tests/agent_executor_runtime/test_executor_install_postgres.py'],
                cwd=repo,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=240)
        print((evidence/'postgres.log').read_text()[-16000:]);return result.returncode
    finally:
        if started:
            run('pg_ctl','-D',root/'data','-m','fast','-w','stop',check=False)
            stopped=run('pg_ctl','-D',root/'data','status',check=False).returncode==3
            if not stopped:raise RuntimeError('fixture shutdown unconfirmed; retained '+str(root))
        if not started or stopped:shutil.rmtree(root)

if __name__=='__main__':raise SystemExit(main())
