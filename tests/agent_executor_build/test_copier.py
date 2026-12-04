"""Tools-side preparation against a registry-prepared launch (synthetic mount/owners)."""
import hashlib
import os
from pathlib import Path
import time

import pytest
from services.agent_executor_build import copier
from services.agent_executor_build import preparation
from services.agent_executor_build.tree import Tree,Refused
from tests.agent_executor_linux.test_build_registry import build_registry,deadline  # noqa: F401 (fixture)


@pytest.fixture
def launch(build_registry,monkeypatch):
    b=build_registry;registry,plans=b['registry'],b['plans']
    registry.prepare(plans['tools'],deadline=deadline());paths=registry.resolve(plans['tools'],deadline=deadline()).build
    owners=b['owners']
    def owned_tree(root,*,identity=None):
        """TEST ONLY: compare identity with the recorded intended owners."""
        tree=Tree(root);tree.identity=tuple(preparation.identity(os.fstat(tree.fd)))
        if identity is not None and tuple(identity)!=tree.identity:tree.close();raise Refused('task_root_changed')
        return tree
    monkeypatch.setattr(copier,'open_tree',owned_tree)
    monkeypatch.setattr(copier,'CONFIG',paths.config_directory);monkeypatch.setattr(copier,'BASE',paths.base_tree)
    monkeypatch.setattr(copier,'WORKSPACE',paths.workspace);monkeypatch.setattr(copier,'SPOOL',paths.control+'/ready.json')
    monkeypatch.setattr(copier,'CONFIG_OWNER',os.geteuid()) # TEST ONLY; production root-owned config
    return b,paths


def test_copy_then_single_readiness_then_tools_on_workspace(launch):
    b,paths=launch
    tools=copier.prepare(deadline=time.monotonic()+30)
    try:
        assert Path(paths.workspace,'tests/credential_fixture.py').read_text()=='fixture = True\n'
        assert os.access(Path(paths.workspace,'run'),os.X_OK) and os.readlink(Path(paths.workspace,'alias'))=='tests'
        assert tools.call('build_list',{'path':''})['entries'][0]['name']=='alias'
    finally:tools.tests.close();tools.tree.close()
    receipt=preparation.ready(paths)
    assert receipt==hashlib.sha256(paths.expected_ready_json.encode()).hexdigest()
    # A second run (restart of the same launch) never re-copies or re-writes.
    with pytest.raises(Refused,match='workspace_not_empty'):copier.prepare(deadline=time.monotonic()+30)
    assert preparation.ready(paths)==receipt


def test_changed_base_tree_refuses_before_any_workspace_write(launch):
    b,paths=launch;target=Path(paths.base_tree,'tests/credential_fixture.py')
    os.chmod(target.parent,0o755);os.chmod(target,0o644);target.write_text('fixture = False\n');os.chmod(target,0o444)
    with pytest.raises(Refused):copier.prepare(deadline=time.monotonic()+30)
    assert os.listdir(paths.workspace)==[] and Path(paths.control,'ready.json').stat().st_size==0


def test_wrong_workspace_identity_refuses(launch):
    b,paths=launch;b['owners'][os.lstat(paths.workspace).st_ino]=(0,0)
    with pytest.raises(Refused):copier.prepare(deadline=time.monotonic()+30)
    assert Path(paths.control,'ready.json').stat().st_size==0


def test_expired_preparation_deadline_writes_no_readiness(launch):
    b,paths=launch
    with pytest.raises(Refused):copier.prepare(deadline=time.monotonic()-1)
    assert Path(paths.control,'ready.json').stat().st_size==0 and preparation.ready(paths) is None


def test_edited_config_or_manifest_refuses(launch):
    b,paths=launch;target=Path(paths.config_directory,'manifest.json')
    os.chmod(paths.config_directory,0o755);raw=target.read_bytes();target.unlink();target.write_bytes(raw+b' ');os.chmod(target,0o444)
    with pytest.raises((Refused,ValueError)):copier.prepare(deadline=time.monotonic()+30)
    assert os.listdir(paths.workspace)==[]
