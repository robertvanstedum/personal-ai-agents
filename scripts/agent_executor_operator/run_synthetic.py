"""Run only fake-engine acceptance under shared heavy_job.py; never calls Docker."""
from pathlib import Path
import os,signal,subprocess,sys,tempfile
root=Path(__file__).resolve().parents[2]
evidence=root/'tests/agent_executor_operator/evidence';evidence.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='operator-synthetic-',dir='/private/tmp') as tmp:
    env={'PATH':os.environ['PATH'],'HOME':tmp,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','PYTHONDONTWRITEBYTECODE':'1'}
    with (evidence/'pytest.log').open('w') as log:
        process=subprocess.Popen([sys.executable,'-m','pytest','-q','-ra','-p','no:cacheprovider',
            '--basetemp='+tmp+'/cases','--junitxml='+str(evidence/'pytest.xml'),
            'tests/agent_executor_operator/test_operator.py'],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:code=process.wait(timeout=80)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=3);code=124
    print((evidence/'pytest.log').read_text()[-9000:]);raise SystemExit(code)
