"""Reviewer seat launch: one exact edition's result tree as the readonly checkout.

Same synthetic seams as the build registry tests (no root, no real mounts on
the Mac). The host readonly bind mount and container view are proven on staging.
"""
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent,REVIEW_PROFILE,ContractRefused
from core.agent_publisher.git_base import BaseSnapshot,BaseSnapshotRef
from core.agent_publisher.git_delta_artifact import AtomicRefSet,GitDeltaArtifact
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux import registry as r
from services.agent_executor_linux import build_workspace as bw
from services.agent_executor_linux.config import create_body,plan_copy,verify_container
from services.agent_executor_linux.docker_api import EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_linux.review_checkout import install_review_checkout
from tests.agent_executor_linux.test_build_registry import deadline,make_repo,owner_seam,unseal
from tests.agent_executor_linux.test_config import inspect_document
from tests.agent_executor_linux.test_registry import synthetic_mount
from tests.agent_publisher_git.test_delta_artifact import commit,tree_objects


def edition(root,base_sha):
    doc,_,path=bw.registered_base(root,base_sha,deadline=deadline())
    ref=BaseSnapshotRef(**doc['reference'])
    base=BaseSnapshot.open_verified(root=str(path/'snapshot'),reference=ref,limits=bw.limits())
    tree,objs=tree_objects({'tests/credential_fixture.py':('100644',b'fixture = True\n'),
                            'run':('100755',b'#!/bin/sh\nexit 0\n'),'alias':('120000',b'tests'),
                            'tests/new_test.py':('100644',b'def test_new():\n    assert True\n'),
                            # Export rules must not change what the reviewer reads.
                            '.gitattributes':('100644',b'* text eol=crlf export-subst\nrun export-ignore\n')})
    result=commit(tree,ref.base_commit,'result')
    raw=GitDeltaArtifact.create(base=base,result_commit=result,
        new_objects=tuple(o for o in objs.values() if base.metadata(o.oid) is None),
        effect=AtomicRefSet('repo',str(uuid4())),limits=bw.limits())
    return raw,result.oid


@pytest.fixture
def review_registry(tmp_path,monkeypatch):
    source=make_repo(tmp_path);root,repo,base_commit,_=source;owners={}
    owner_seam(monkeypatch,owners);mounts=synthetic_mount(monkeypatch)
    monkeypatch.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root 65531.
    r.register_worker(root,'reviewer',identity_ref='separate-reviewer-seat-sign-in-receipt')
    base=bw.capture_base(root,repo,base_commit,repository_id='repo',deadline=deadline())
    raw,result=edition(root,base)
    import hashlib
    artifact=hashlib.sha256(raw).hexdigest()
    installed=install_review_checkout(root,raw,artifact_sha256=artifact,result_revision=result,deadline=deadline())
    checkout=r.seal_checkout(root,installed,mounts=mounts,deadline=deadline())
    def closure(value,kind='source'):
        source_root=tmp_path/str(uuid4());source_root.mkdir(mode=0o700)
        if kind=='source':
            for name in value['files']:
                data=('retained '+name).encode();(source_root/name).write_bytes(data);value['files'][name]=r.sha(data)
        raw=json.dumps(value,indent=2).encode();path=tmp_path/(str(uuid4())+'.json');path.write_bytes(raw);path.chmod(0o600)
        return r.install_closure(root,path,r.sha(raw),deadline=deadline(),kind=kind,source_root=source_root)
    code=closure({'files':{'code.py':'1'*64}});config=closure({'files':{'config.py':'2'*64}});relay=closure({'files':{'relay.py':'3'*64}})
    profile=Profile('principal','repo',result,'sha256:'+'1'*64,'sha256:'+'2'*64,code,config,'sha256:'+'5'*64,
                    'review-checkout','reviewer','relay',profile_id=REVIEW_PROFILE)
    build=closure({'schema':'retained-executor-build/1','images':{'cli':profile.cli_image,'tools':profile.tools_image},
        'code_manifest':code,'config_manifest':config,'relay_manifest':relay,'relay_ref':profile.relay_ref,
        'checkout_projection_sha256':checkout['projection_sha256']},'build')
    kernel=LinuxCgroups();monkeypatch.setattr(kernel,'_boot',lambda:'fixture-boot');monkeypatch.setattr(kernel,'_mount',lambda relative:(1,'0:1'))
    monkeypatch.setattr(kernel,'_parent',lambda relative:(os.open(root,os.O_RDONLY|os.O_DIRECTORY),None))
    common=dict(checkout=checkout,code_manifest=code,config_manifest=config,relay_manifest=relay,build_manifest=build,
        image_environments={'cli':['LANG=C.UTF-8'],'tools':['LANG=C.UTF-8']},network_id='9'*64,
        cgroup_parents={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'},kernel=kernel)
    r.register_profile(root,profile,deadline=deadline(),**common)
    intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',REVIEW_PROFILE,profile.digest,'repo',result,
        'review packet',(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
    store=Store(tmp_path/'store');plans={role:profile.spec(intent,'operator',role) for role in ('cli','tools')}
    row={'digest':intent.digest,'intent':asdict(intent),'operator':'operator','terminal':None,'stop':False,'ambiguous':False,
         'boot':'fixture-boot','roles':{role:{'spec':plan,'id':None,'start':False,'create':True} for role,plan in plans.items()}}
    store.insert(intent.launch_id,row)
    registry=r.FilesystemRegistry(root=root,ownership=store,kernel=kernel,mounts=mounts)
    yield dict(registry=registry,plans=plans,root=root,raw=raw,artifact=artifact,result=result,base=base,
               base_commit=base_commit,profile=profile,common=common,checkout=checkout)
    unseal(tmp_path)


def test_review_launch_reads_exactly_the_edition_result_tree_readonly(review_registry):
    b=review_registry;registry,plans=b['registry'],b['plans']
    assert plans['tools']['command_profile']=='review-tools-v1' and plans['cli']['command_profile']==REVIEW_PROFILE
    registry.prepare(plans['tools'],deadline=deadline())
    tools=registry.resolve(plans['tools'],deadline=deadline());cli=registry.resolve(plans['cli'],deadline=deadline())
    assert tools.build is None and cli.build is None
    assert r.worker_identity(b['root'],'reviewer',deadline=deadline())=='separate-reviewer-seat-sign-in-receipt'
    tree=Path(tools.checkout)
    assert (tree/'tests/new_test.py').read_text().startswith('def test_new')
    assert (tree/'tests/credential_fixture.py').read_text()=='fixture = True\n'
    assert (tree/'run').read_bytes()==b'#!/bin/sh\nexit 0\n' and os.access(tree/'run',os.X_OK)
    assert not (tree/'alias').exists()  # symlinks are never extracted
    manifest=json.loads((tree.parent/'manifest.json').read_text())
    assert manifest['commit']==b['result'] and manifest['projection']['omitted'].keys()=={'alias'}
    t=create_body(tools);c=create_body(cli)
    mounts={m['Target']:(m['Source'],m['ReadOnly']) for m in t['HostConfig']['Mounts']}
    assert mounts=={'/checkout':(str(tree),True),'/run/executor-start':(tools.gate_directory,True)}
    assert t['Entrypoint']==['/opt/executor-tools/tools-gated-entrypoint'] and t['HostConfig']['NetworkMode']=='none'
    assert t['HostConfig']['Memory']==536870912
    cmounts={m['Target'] for m in c['HostConfig']['Mounts']}
    assert cmounts=={'/work','/run/research','/run/research/brief.txt','/run/executor-start'}
    assert c['Entrypoint']==['/opt/executor-tools/cli-gated-entrypoint']
    for resolved,cid in ((tools,'b'*64),(cli,'a'*64)):
        doc=inspect_document(resolved,cid);assert verify_container(doc,resolved,cid)==resolved.plan


def test_review_checkout_is_bound_to_the_exact_edition(review_registry,tmp_path):
    b=review_registry;root=b['root']
    with pytest.raises(EngineUnavailable):
        install_review_checkout(root,b['raw'],artifact_sha256='0'*64,result_revision=b['result'],deadline=deadline())
    with pytest.raises(EngineUnavailable):
        install_review_checkout(root,b['raw'],artifact_sha256=b['artifact'],result_revision='f'*40,deadline=deadline())
    with pytest.raises(EngineUnavailable):  # the same edition is never installed over itself
        install_review_checkout(root,b['raw'],artifact_sha256=b['artifact'],result_revision=b['result'],deadline=deadline())
    assert not [n for n in os.listdir(root/'checkouts') if n.startswith('.')]  # scratch always removed
    # A review profile cannot name a checkout of another commit.
    other=Profile('principal','repo',b['base_commit'],*[getattr(b['profile'],k) for k in
        ('cli_image','tools_image','code_digest','config_digest','egress_digest')],'other','reviewer','relay',
        profile_id=REVIEW_PROFILE)
    with pytest.raises(EngineUnavailable):r.register_profile(root,other,deadline=deadline(),**b['common'])


def test_review_profile_command_profiles_are_fixed_per_role(review_registry):
    plans=review_registry['plans']
    for role,bad in (('tools','research-tools-v1'),('tools',REVIEW_PROFILE),('cli','review-tools-v1'),('cli','other')):
        plan=dict(plans[role],command_profile=bad)
        try:
            copied=plan_copy(plan)
        except EngineUnavailable:
            continue
        # A different but known command profile parses; resolve then refuses it
        # because the retained profile's own spec differs.
        assert copied['command_profile']=='research-tools-v1'
        with pytest.raises(EngineUnavailable):review_registry['registry'].resolve(plan,deadline=deadline())
    with pytest.raises(ContractRefused):
        LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev','claude-subscription-review-v2','sha256:'+'0'*64,
                     'repo','a'*40,'x',(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
