"""Only synthetic data fixtures; copier does not execute repository code."""
from dataclasses import replace
import os
import time
import pytest
from services.agent_executor_build.tree import Tree,Refused
from services.agent_executor_build.materialize import BaseManifest,copy


def fixture(tmp_path):
    source=tmp_path/'base';source.mkdir();(source/'.github').mkdir();(source/'.github'/'x').write_bytes(b'fixed')
    (source/'bin').mkdir();(source/'bin'/'check').write_bytes(b'not executed');(source/'bin'/'check').chmod(0o755)
    (source/'alias').symlink_to('bin/check');dest=tmp_path/'task';dest.mkdir()
    return source,dest,(('alias','bin/check'),)


def test_exact_full_tree_modes_and_declared_symlink_preserved(tmp_path):
    source,dest,links=fixture(tmp_path);end=time.monotonic()+3
    with Tree(str(source)) as src,Tree(str(dest)) as dst:
        entries=src.snapshot(deadline=end,symlinks=links);manifest=BaseManifest.from_entries('a'*40,entries)
        assert BaseManifest.decode(manifest.encode())==manifest
        assert copy(src,dst,manifest,deadline=end,symlinks=links)==manifest.tree_oid
        assert dst.snapshot(deadline=end,symlinks=links)==entries
        with pytest.raises(Refused,match='workspace_not_empty'):copy(src,dst,manifest,deadline=end,symlinks=links)
    assert os.readlink(dest/'alias')=='bin/check'


def test_changed_base_and_manifest_refuse_before_any_destination_write(tmp_path):
    source,dest,links=fixture(tmp_path);end=time.monotonic()+3
    with Tree(str(source)) as src,Tree(str(dest)) as dst:
        manifest=BaseManifest.from_entries('a'*40,src.snapshot(deadline=end,symlinks=links))
        (source/'.github'/'x').write_bytes(b'tampered')
        with pytest.raises(Refused):copy(src,dst,manifest,deadline=end,symlinks=links)
        assert list(dest.iterdir())==[]


def test_partial_copy_is_retained_and_never_repaired(tmp_path,monkeypatch):
    source,dest,links=fixture(tmp_path);end=time.monotonic()+3
    with Tree(str(source)) as src,Tree(str(dest)) as dst:
        manifest=BaseManifest.from_entries('a'*40,src.snapshot(deadline=end,symlinks=links))
        real=os.write
        def interrupted(fd,raw):
            real(fd,raw[:1]);raise OSError('synthetic interruption')
        with monkeypatch.context() as patch:
            patch.setattr(os,'write',interrupted)
            with pytest.raises(OSError):copy(src,dst,manifest,deadline=end,symlinks=links)
        assert list(dest.iterdir())
        with pytest.raises(Refused,match='workspace_not_empty'):copy(src,dst,manifest,deadline=end,symlinks=links)
