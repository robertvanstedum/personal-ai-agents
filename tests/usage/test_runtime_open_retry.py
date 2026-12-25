import os
from pathlib import Path
import pytest
from services.usage import usage_record as u

def submit(folder,n,emitter='runtime-stream'):
    assert u.record(str(folder),emitter=emitter,actor='mc',kind='model',route='openclaw/mc-agent',status='ok',cost_source='none',cost_usd=None,correlation_id=str(n))
    u.flush()

def test_outage(tmp_path,monkeypatch):
    submit(tmp_path,1)
    path,=tmp_path.glob('usage-*.jsonl')
    backup=tmp_path/'before'
    path.rename(backup)
    path.mkdir()
    orig=os.open
    calls=[]
    def opening(name,*args):
        if Path(name)==path and not calls:
            calls.append(name)
            try:
                return orig(name,*args)
            finally:
                path.rmdir()
                backup.rename(path)
        return orig(name,*args)
    with monkeypatch.context() as m:
        m.setattr(os,'open',opening)
        submit(tmp_path,2)
    submit(tmp_path,3)
    rows=u.read(str(tmp_path))
    assert [r['correlation_id'] for r in rows]==['1','2','3']
    assert all(r['cost_usd'] is None for r in rows)

@pytest.mark.parametrize('stage,emitter,count',[('open','runtime-stream',6),('open','gateway',1),('write','runtime-stream',1)])
def test_no_unsafe_retry(tmp_path,monkeypatch,stage,emitter,count):
    calls=[]
    orig=os.write
    def fail(*args):
        calls.append(1)
        if stage=='write':
            orig(*args)
        raise OSError('test')
    with monkeypatch.context() as m:
        m.setattr(os,stage,fail)
        submit(tmp_path,2,emitter)
    assert len(calls)==count
    assert len(u.read(str(tmp_path)))==int(stage=='write')
