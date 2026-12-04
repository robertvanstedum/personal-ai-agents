"""Real repository size: opt-in (MINIMOI_REAL_SIZE=1), writes ~700 MB under tmp.

Mount and owners are the same synthetic seams as the registry tests; sizes,
file counts, symlinks, verification and timings are the real tree's.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

import pytest
from core.minimoi_actions.context import ActionContractError
from services.agent_executor_linux import registry as r
from services.agent_executor_linux import build_workspace as bw
from services.agent_executor_build import copier,preparation
from services.agent_executor_build.tree import Tree,Refused
from tests.agent_executor_linux.test_build_registry import SyntheticImages,owner_seam,unseal

pytestmark=pytest.mark.skipif(os.environ.get('MINIMOI_REAL_SIZE')!='1',reason='real-size run is opt-in')
REPO=Path(__file__).resolve().parents[2]


def git(repo,*args,env=None):
    return subprocess.run(['/usr/bin/git','-C',str(repo),*args],capture_output=True,check=True,
                          env={**os.environ,**(env or {})}).stdout.decode().strip()


@pytest.fixture
def clone(tmp_path):
    target=tmp_path/'clone'
    subprocess.run(['/usr/bin/git','clone','-q','--no-checkout','--shared',git(REPO,'rev-parse','--path-format=absolute','--git-common-dir'),str(target)],check=True)
    yield target,git(REPO,'rev-parse','HEAD')
    unseal(tmp_path);shutil.rmtree(tmp_path,ignore_errors=True)


def test_real_head_is_refused_for_names_the_publisher_does_not_accept(clone,tmp_path):
    repo,head=clone;root=tmp_path/'registry';root.mkdir(mode=0o700);r.initialize(root)
    with pytest.raises(ActionContractError,match='publisher_delta_path'):
        bw.capture_base(root,repo,head,repository_id='personal-ai-agents',deadline=time.monotonic()+120)


def test_real_tree_without_those_names_prepares_within_the_limit(clone,tmp_path,monkeypatch):
    repo,head=clone;index=tmp_path/'index';env={'GIT_INDEX_FILE':str(index)}
    git(repo,'read-tree',head,env=env)
    names=[n for n in git(repo,'ls-files','-z',env=env).split('\0') if ':' in n]
    assert len(names)==14
    for name in names:git(repo,'rm','-q','--cached','--',name,env=env)
    tree=git(repo,'write-tree',env=env)
    commit=git(repo,'-c','user.name=fixture','-c','user.email=fixture@invalid','commit-tree',tree,'-p',head,'-m','real tree without colon names')
    root=tmp_path/'registry';root.mkdir(mode=0o700);r.initialize(root);timings={}
    start=time.monotonic();base=bw.capture_base(root,repo,commit,repository_id='personal-ai-agents',deadline=time.monotonic()+300)
    timings['capture_verify_extract_s']=round(time.monotonic()-start,1)
    owners={};owner_seam(monkeypatch,owners);images=SyntheticImages(owners)
    launch=root/'launches'/str(uuid4());launch.mkdir(mode=0o700)
    settings={'base':base,'tests':[['unit',['tests'],60]]}
    recorded=bw.prepare(launch,images,launch_id=launch.name,intent_digest='sha256:'+'1'*64,profile_digest='sha256:'+'2'*64,
                        settings=settings,root=root,make_gate=r._make_gate,deadline=time.monotonic()+30)
    paths=bw.resolve(launch,images,recorded,root=root,snapshot_gate=r._gate_snapshot,deadline=time.monotonic()+30)
    def owned_tree(path,*,identity=None):
        t=Tree(path);t.identity=tuple(preparation.identity(os.fstat(t.fd)))
        if identity is not None and tuple(identity)!=t.identity:t.close();raise Refused('task_root_changed')
        return t
    monkeypatch.setattr(copier,'open_tree',owned_tree)
    for name,value in (('CONFIG',paths.config_directory),('BASE',paths.base_tree),('WORKSPACE',paths.workspace),
                       ('SPOOL',paths.control+'/ready.json'),('CONFIG_OWNER',os.geteuid())):
        monkeypatch.setattr(copier,name,value)
    start=time.monotonic();tools=copier.prepare(deadline=start+copier.MAX_PREPARATION_SECONDS)
    timings['container_copy_s']=round(time.monotonic()-start,1)
    tools.tests.close();tools.tree.close()
    assert timings['container_copy_s']<copier.MAX_PREPARATION_SECONDS
    assert preparation.ready(paths)==hashlib.sha256(paths.expected_ready_json.encode()).hexdigest()
    config=json.loads(Path(paths.config_directory,'build.json').read_bytes())
    entries=[os.path.join(d,n) for d,dirs,files in os.walk(paths.workspace) for n in files+dirs
             if n in files or os.path.islink(os.path.join(d,n))]
    count=len(entries);size=sum(os.lstat(e).st_size for e in entries if not os.path.islink(e))
    assert count==len(git(repo,'ls-tree','-r',commit).splitlines()) and len(config['symlinks'])==2
    print('REAL_SIZE',json.dumps({**timings,'files':count,'bytes':size,'symlinks':config['symlinks']}))
