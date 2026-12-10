import importlib.util
import json
from pathlib import Path
import pytest

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('terminal_package',ROOT/'scripts/agent_terminal_return/package.py')
pack=importlib.util.module_from_spec(spec);spec.loader.exec_module(pack)


def inventory():
    return dict(image='example.invalid/approved@sha256:'+'a'*64,
                files={p:pack.sha(ROOT/p) for p in pack.closure() if not p.startswith('services/agent_terminal_return/')})


def test_precise_overlay_and_dependency_manifest(tmp_path):
    base=inventory();base['files']['core/lead_wake/publication.py']='b'*64
    result=pack.package(base,tmp_path/'context')
    assert 'core/lead_wake/publication.py' in result['overlay']
    assert 'minimoi_portal/guild_ui/conversations.py' in result['files']
    assert 'minimoi_portal/guild_ui/conversations.py' not in result['overlay']
    assert 'contracts/cos/v1/conversation.schema.json' in result['files']
    assert all(p.startswith(('services/agent_terminal_return/','scripts/agent_terminal_return/')) or p=='core/lead_wake/publication.py' for p in result['overlay'])
    docker=(tmp_path/'context/Dockerfile').read_text()
    assert 'TERMINAL_RETURN_ENABLED=0' in docker
    assert '["python", "-m", "scripts.agent_terminal_return.preflight", "--serve"]' in docker


def test_unapproved_base_difference_refused_before_writing(tmp_path):
    base=inventory();base['files']['minimoi_portal/guild_ui/conversations.py']='b'*64
    with pytest.raises(ValueError,match='owner reconciliation'):pack.package(base,tmp_path/'context')
    assert not (tmp_path/'context').exists()


def test_unpinned_base_refused(tmp_path):
    base=inventory();base['image']='example.invalid/approved:latest'
    with pytest.raises(ValueError,match='digest-pinned'):pack.package(base,tmp_path/'context')


def test_absent_dependency_copied_exactly(tmp_path):
    base=inventory();del base['files']['core/canonical_json.py']
    result=pack.package(base,tmp_path/'context')
    assert result['overlay']['core/canonical_json.py']==pack.sha(ROOT/'core/canonical_json.py')


def test_preflight_hash_and_runtime_import_failures(tmp_path,monkeypatch):
    spec=importlib.util.spec_from_file_location('terminal_preflight',ROOT/'scripts/agent_terminal_return/preflight.py')
    pre=importlib.util.module_from_spec(spec);spec.loader.exec_module(pre)
    path=tmp_path/'source.py';path.write_text('original')
    manifest={'files':{'source.py':pack.sha(path)}}
    path.write_text('substituted')
    with pytest.raises(RuntimeError,match='source mismatch'):pre.verify(tmp_path,manifest)
    path.write_text('original')
    monkeypatch.setattr(pre.importlib.util,'find_spec',lambda _:None)
    with pytest.raises(RuntimeError,match='dependency absent'):pre.verify(tmp_path,manifest)
    monkeypatch.setattr(pre.importlib.util,'find_spec',lambda _:object())
    def broken(_):raise ImportError('compiled dependency broken')
    monkeypatch.setattr(pre.importlib,'import_module',broken)
    with pytest.raises(ImportError,match='compiled'):pre.verify(tmp_path,manifest)
