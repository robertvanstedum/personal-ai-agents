"""Guard externally with heavy_job.py; disposable synthetic files only."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

root=Path(__file__).resolve().parents[2]
evidence=root/'tests/agent_executor_tools/evidence';evidence.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(prefix='rt-',dir='/private/tmp') as tmp:
    env={'PATH':os.environ['PATH'],'HOME':tmp,'PYTEST_DISABLE_PLUGIN_AUTOLOAD':'1','PYTHONDONTWRITEBYTECODE':'1'}
    with (evidence/'pytest.log').open('w') as log:
        result=subprocess.run([sys.executable,'-m','pytest','-q','-ra','-p','no:cacheprovider',
            '--basetemp='+tmp+'/cases','--junitxml='+str(evidence/'pytest.xml'),
            'tests/agent_executor_tools/test_research.py'],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT,timeout=45)
    print((evidence/'pytest.log').read_text()[-7000:])
    raise SystemExit(result.returncode)
