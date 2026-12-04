import hashlib
import json
from pathlib import Path
import sys
import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts/agent_framework_recovery'))
import retained as R


def spec(tmp_path,role='source'):
    source=tmp_path/'synthetic.py';source.write_text('print("synthetic")\n')
    config=tmp_path/'spec.json'
    config.write_text(json.dumps({'platform':'synthetic-test-only','inputs':[
        dict(path=str(source.resolve()),role=role,sha256=R.digest(source))]}))
    return config,source


def test_retains_actual_bytes_and_never_claims_rebuild(tmp_path):
    config,source=spec(tmp_path)
    result=R.prepare(config,tmp_path/'bundle')
    assert R.verify(tmp_path/'bundle')==result
    assert (tmp_path/'bundle').stat().st_mode & 0o077 == 0
    assert result['retention']=='PASS' and result['rebuild']=='BLOCKED'
    assert 'wheel' in result['missing_roles']
    source.unlink()
    assert R.verify(tmp_path/'bundle')==result


@pytest.mark.parametrize('change',['digest','extra','symlink','traversal','overclaim'])
def test_modified_bundle_refused(tmp_path,change):
    config,_=spec(tmp_path);bundle=tmp_path/'bundle';R.prepare(config,bundle)
    manifest=json.loads((bundle/'manifest.json').read_text())
    retained=bundle/manifest['inputs'][0]['path']
    if change=='digest': retained.write_text('changed')
    elif change=='extra': (bundle/'extra').write_text('extra')
    elif change=='symlink':
        retained.unlink();retained.symlink_to(config)
    elif change=='traversal': manifest['inputs'][0]['path']='../outside'
    else: manifest['rebuild']='PASS'
    (bundle/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError): R.verify(bundle)


def test_prepare_refuses_bad_digest_before_creating_output(tmp_path):
    config,source=spec(tmp_path);source.write_text('changed')
    with pytest.raises(ValueError,match='digest'): R.prepare(config,tmp_path/'bundle')
    assert not (tmp_path/'bundle').exists()


def test_failed_copy_cleans_only_new_destination(tmp_path,monkeypatch):
    config,source=spec(tmp_path)
    def fail(*args): raise OSError('synthetic copy failure')
    monkeypatch.setattr(R.shutil,'copyfile',fail)
    with pytest.raises(OSError): R.prepare(config,tmp_path/'bundle')
    assert not (tmp_path/'bundle').exists() and source.exists()


def test_existing_destination_never_deleted(tmp_path):
    config,_=spec(tmp_path);bundle=tmp_path/'bundle';bundle.mkdir()
    (bundle/'keep').write_text('sentinel')
    with pytest.raises(FileExistsError): R.prepare(config,bundle)
    assert (bundle/'keep').read_text()=='sentinel'


def test_size_budget_refused(tmp_path,monkeypatch):
    config,_=spec(tmp_path);monkeypatch.setattr(R,'MAX_BYTES',1)
    with pytest.raises(ValueError,match='budget'): R.prepare(config,tmp_path/'bundle')


def test_wheel_role_requires_actual_wheel_filename(tmp_path):
    config,_=spec(tmp_path,'wheel')
    with pytest.raises(ValueError,match='wheel'): R.prepare(config,tmp_path/'bundle')


@pytest.mark.parametrize('field,value',[('inputs',[]),('platform',''),('retention','FAIL'),('missing_roles',[])])
def test_manifest_summary_cannot_overstate_inventory(tmp_path,field,value):
    config,_=spec(tmp_path);bundle=tmp_path/'bundle';R.prepare(config,bundle)
    manifest=json.loads((bundle/'manifest.json').read_text())
    manifest[field]=value
    (bundle/'manifest.json').write_text(json.dumps(manifest))
    with pytest.raises(ValueError): R.verify(bundle)
