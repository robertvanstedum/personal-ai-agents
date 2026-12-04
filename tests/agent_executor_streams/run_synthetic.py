"""Guard via heavy_job.py; local Unix IPC and disposable synthetic artifacts only."""
from pathlib import Path
import os,signal,subprocess,sys,tempfile
root=Path(__file__).resolve().parents[2];evidence=root/'tests/agent_executor_streams/evidence';evidence.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='streams-',dir='/private/tmp') as tmp:
    env={'PATH':os.environ['PATH'],'HOME':tmp,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','PYTHONDONTWRITEBYTECODE':'1'}
    with (evidence/'pytest.log').open('w') as log:
        p=subprocess.Popen([sys.executable,'-m','pytest','-q','-ra','-p','no:cacheprovider','--ignore=tests/agent_executor_streams/evidence','--basetemp='+tmp+'/t',
            '--junitxml='+str(evidence/'pytest.xml'),'tests/agent_executor_streams'],cwd=root,env=env,
            stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:code=p.wait(timeout=55)
        except subprocess.TimeoutExpired:os.killpg(p.pid,signal.SIGKILL);p.wait(timeout=3);code=124
    print((evidence/'pytest.log').read_text()[-7000:]);raise SystemExit(code)
