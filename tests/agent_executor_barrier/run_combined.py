"""Guarded combined local suites; excludes all frozen evidence snapshots."""
from pathlib import Path
import os,signal,subprocess,sys,tempfile
root=Path(__file__).resolve().parents[2];evidence=root/'tests/agent_executor_barrier/evidence'
with tempfile.TemporaryDirectory(prefix='gate-all-',dir='/private/tmp') as tmp:
    env={'PATH':os.environ['PATH'],'HOME':tmp,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','PYTHONDONTWRITEBYTECODE':'1'}
    suites=['tests/agent_executor_barrier','tests/agent_executor_relay','tests/agent_executor_streams']
    with (evidence/'combined.log').open('w') as log:
        cmd=[sys.executable,'-m','pytest','-q','-ra','-p','no:cacheprovider','--basetemp='+tmp+'/t','--junitxml='+str(evidence/'combined.xml')]
        cmd += ['--ignore='+suite+'/evidence' for suite in suites]+suites
        p=subprocess.Popen(cmd,cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:code=p.wait(timeout=55)
        except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=3);code=124
    print((evidence/'combined.log').read_text()[-9000:]);raise SystemExit(code)
