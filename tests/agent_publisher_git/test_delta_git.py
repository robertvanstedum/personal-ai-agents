"""Guarded actual Git compatibility; no network or caller repository mutation."""
import os
import subprocess
from core.agent_publisher.git_base import BaseSnapshot,write_base_snapshot,RawGitObject
from tests.agent_publisher_git.test_delta_artifact import LIMITS,tree_objects,commit,delta
from dataclasses import replace


def test_actual_long_git_history_large_base_small_delta(tmp_path):
    repo=tmp_path/'source.git';env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1'}
    def git(*args,data=None):
        return subprocess.run(['/usr/bin/git','--git-dir',str(repo),'-c','core.hooksPath=/dev/null',*args],input=data,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,check=True,timeout=10,env=env).stdout
    git('init','--bare','--template=',str(repo))
    def store(obj):assert git('hash-object','-w','-t',obj.kind,'--stdin',data=obj.data).strip().decode()==obj.oid
    old_tree,old_objects=tree_objects({'historical-only':('100644',b'h'*10000000)})
    for obj in old_objects.values():store(obj)
    parent=commit(old_tree,message='historical large content');store(parent)
    files={'large-current':('100644',b'b'*9000000),'nested/run':('100644',b'run')}
    tree,objects=tree_objects(files)
    for obj in objects.values():store(obj)
    for n in range(70):parent=commit(tree,parent.oid,str(n));store(parent)
    git('update-ref','refs/heads/base',parent.oid)
    assert int(git('rev-list','--count','refs/heads/base'))==71
    root=tmp_path/'snapshot';root.mkdir(mode=0o700)
    captured=RawGitObject('commit',git('cat-file','commit',parent.oid))
    ref=write_base_snapshot(root=root,repository_id='repo',base_commit=captured,objects=objects.values(),limits=LIMITS)
    base=BaseSnapshot.open_verified(root=root,reference=ref,limits=LIMITS)
    small=replace(LIMITS,max_new_raw_bytes=65536)
    raw,validated=delta(base,{**files,'nested/run':('100755',b'run'),'new':('100644',b'new')},limits=small)
    assert len(raw)<5000 and len(list((root/'objects').iterdir()))==len(objects)+1
    assert all(base.metadata(oid) is None for oid in old_objects)
    for obj in validated.new_objects.values():store(obj)
    git('fsck','--strict','--no-reflogs',validated.result_commit_oid)
    changed=set(git('diff-tree','--no-commit-id','--name-only','-r',parent.oid,validated.result_commit_oid).decode().splitlines())
    leaf_changes={c.path for c in validated.change_manifest if c.before_mode!='40000' and c.after_mode!='40000'}
    assert changed==leaf_changes=={'nested/run','new'}
