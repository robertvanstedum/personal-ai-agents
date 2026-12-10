"""Reviewer seat launch: one exact edition's result tree as the readonly checkout.

Same synthetic seams as the build registry tests (no root, no real mounts on
the Mac). The host readonly bind mount and container view are proven on staging.
"""
from dataclasses import asdict,replace
import hashlib
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent,REVIEW_PROFILE,ContractRefused
from core.agent_publisher.git_base import BaseSnapshot,BaseSnapshotRef
from core.agent_publisher.git_delta_artifact import AtomicRefSet,GitDeltaArtifact
from services.agent_executor_operator.profile import EDITION_CHECKOUT,EDITION_COMMIT,Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux import registry as r
from services.agent_executor_linux import build_workspace as bw
from services.agent_executor_linux.config import create_body,plan_copy,verify_container
from services.agent_executor_linux.docker_api import EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_linux.review_checkout import ReadOnlyBind,_installing,install_review_checkout,install_review_edition,remount_editions
from services.agent_executor_runtime.closure import QUALIFICATION_FILE,RuntimeClosure
from services.agent_executor_runtime.configuration import OPERATION,TRANSPORT,RuntimeRefused
from tests.agent_executor_linux.test_build_registry import deadline,make_repo,owner_seam,unseal
from tests.agent_executor_linux.test_config import inspect_document
from tests.agent_executor_linux.test_registry import synthetic_mount
from tests.agent_publisher_git.test_delta_artifact import commit,tree_objects


class Binds:
    """TEST ONLY host bind mounts; the real ones are proven on staging."""
    def __init__(self):self.points=set();self.calls=0
    def ensure(self,tree,*,deadline):
        if str(tree) not in self.points:self.points.add(str(tree));self.calls+=1


def edition(root,base_sha,extra=None,operation=None):
    doc,_,path=bw.registered_base(root,base_sha,deadline=deadline())
    ref=BaseSnapshotRef(**doc['reference'])
    base=BaseSnapshot.open_verified(root=str(path/'snapshot'),reference=ref,limits=bw.limits())
    tree,objs=tree_objects({'tests/credential_fixture.py':('100644',b'fixture = True\n'),
                            'run':('100755',b'#!/bin/sh\nexit 0\n'),'alias':('120000',b'tests'),
                            'tests/new_test.py':('100644',b'def test_new():\n    assert True\n'),
                            # Export rules must not change what the reviewer reads.
                            '.gitattributes':('100644',b'* text eol=crlf export-subst\nrun export-ignore\n'),**(extra or {})})
    result=commit(tree,ref.base_commit,'result')
    raw=GitDeltaArtifact.create(base=base,result_commit=result,
        new_objects=tuple(o for o in objs.values() if base.metadata(o.oid) is None),
        effect=AtomicRefSet(ref.repository_id,operation or str(uuid4())),limits=bw.limits())
    return raw,result.oid


def reviewer_seat(tmp_path,root,monkeypatch,repository='repo',host_id='host-a',operator_id='operator'):
    """Register the one review profile with its retained qualification configuration; no edition in it."""
    def closure(sources,kind='source',**value):
        source_root=tmp_path/str(uuid4());source_root.mkdir(mode=0o700)
        if kind=='source':
            for name,data in sources.items():(source_root/name).write_bytes(data)
            value={'files':{name:r.sha(data) for name,data in sources.items()}}
        raw=json.dumps(value,indent=2).encode();path=tmp_path/(str(uuid4())+'.json');path.write_bytes(raw);path.chmod(0o600)
        return r.install_closure(root,path,r.sha(raw),deadline=deadline(),kind=kind,source_root=source_root)
    code=closure({'code.py':b'code'});relay=closure({'relay.py':b'relay'})
    profile=Profile('principal',repository,EDITION_COMMIT,'sha256:'+'1'*64,'sha256:'+'2'*64,code,'sha256:'+'4'*64,'sha256:'+'5'*64,
                    EDITION_CHECKOUT,'reviewer','relay',profile_id=REVIEW_PROFILE)
    physical=dict(image_environments={'cli':['LANG=C.UTF-8'],'tools':['LANG=C.UTF-8']},network_id='9'*64,
                  cgroup_parents={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'},relay_manifest=relay)
    facts=dict(physical,schema='executor-qualification-configuration/1',host_id=host_id,operator_id=operator_id,
        transport_ref=TRANSPORT,work_kind='task',operation=OPERATION,checkout_projection_sha256=r.EDITION_PROJECTION,
        profile={k:v for k,v in asdict(profile).items() if k!='config_digest'})
    config=closure({QUALIFICATION_FILE:r.canonical(facts)});profile=replace(profile,config_digest=config)
    build=closure(None,'build',schema='retained-executor-build/1',images={'cli':profile.cli_image,'tools':profile.tools_image},
        code_manifest=code,config_manifest=config,relay_manifest=relay,relay_ref=profile.relay_ref,
        checkout_projection_sha256=r.EDITION_PROJECTION)
    kernel=LinuxCgroups();monkeypatch.setattr(kernel,'_boot',lambda:'fixture-boot');monkeypatch.setattr(kernel,'_mount',lambda relative:(1,'0:1'))
    monkeypatch.setattr(kernel,'_parent',lambda relative:(os.open(root,os.O_RDONLY|os.O_DIRECTORY),None))
    common=dict(physical,checkout=None,code_manifest=code,config_manifest=config,build_manifest=build,kernel=kernel)
    r.register_profile(root,profile,deadline=deadline(),**common)
    return profile,common,kernel


@pytest.fixture
def review_registry(tmp_path,monkeypatch):
    source=make_repo(tmp_path);root,repo,base_commit,_=source;owners={}
    owner_seam(monkeypatch,owners);mounts=synthetic_mount(monkeypatch)
    monkeypatch.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root 65531.
    r.register_worker(root,'reviewer',identity_ref='separate-reviewer-seat-sign-in-receipt')
    base=bw.capture_base(root,repo,base_commit,repository_id='repo',deadline=deadline())
    raw,result=edition(root,base)
    artifact=hashlib.sha256(raw).hexdigest();binds=Binds()
    def install(raw=raw,result=result,repository_id='repo'):
        return install_review_edition(root,raw,repository_id=repository_id,artifact_sha256=hashlib.sha256(raw).hexdigest(),
            result_revision=result,binds=binds,mounts=mounts,deadline=deadline())
    checkout=install()
    profile,common,kernel=reviewer_seat(tmp_path,root,monkeypatch)
    store=Store(tmp_path/'store');registry=r.FilesystemRegistry(root=root,ownership=store,kernel=kernel,mounts=mounts)
    def allocate(commit):
        for old in store.active():store.update(old['intent']['launch_id'],lambda row:row.update(terminal={}))  # one at a time
        intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',REVIEW_PROFILE,profile.digest,'repo',commit,
            'review packet',(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
        plans={role:profile.spec(intent,'operator',role) for role in ('cli','tools')}
        assert store.insert(intent.launch_id,{'digest':intent.digest,'intent':asdict(intent),'operator':'operator','terminal':None,
            'stop':False,'ambiguous':False,'boot':'fixture-boot',
            'roles':{role:{'spec':plan,'id':None,'start':False,'create':True} for role,plan in plans.items()}})
        return plans
    def launch(commit):
        plans=allocate(commit);registry.prepare(plans['tools'],deadline=deadline())
        return {role:registry.resolve(plans[role],deadline=deadline()) for role in plans}
    raw2,second=edition(root,base,{'second.txt':('100644',b'second\n')});install(raw2,second)
    binds.points.clear();binds.calls=0;install()
    plans=allocate(result)
    yield dict(registry=registry,plans=plans,install=install,binds=binds,launch=launch,second=second,root=root,raw=raw,artifact=artifact,result=result,base=base,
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


def test_review_checkout_is_bound_to_the_exact_edition(review_registry):
    b=review_registry;root=b['root']
    with pytest.raises(EngineUnavailable):
        install_review_checkout(root,b['raw'],artifact_sha256='0'*64,result_revision=b['result'],deadline=deadline())
    with pytest.raises(EngineUnavailable):
        install_review_checkout(root,b['raw'],artifact_sha256=b['artifact'],result_revision='f'*40,deadline=deadline())
    with pytest.raises(EngineUnavailable):  # another repository's name for this artifact
        b['install'](repository_id='other')
    # A crash before registration leaves a checkout; the next install finds and reuses it.
    again=install_review_checkout(root,b['raw'],artifact_sha256=b['artifact'],result_revision=b['result'],deadline=deadline())
    assert again=={k:v for k,v in b['checkout'].items() if k!='readonly_mount'}
    assert not [n for n in os.listdir(root/'checkouts') if n.startswith('.')]  # scratch always removed
    # A sealed checkout cannot be registered as another commit's tree.
    with pytest.raises(EngineUnavailable):
        r.register_edition(root,repository_id='repo',commit=b['base_commit'],checkout=b['checkout'],mounts=b['registry'].mounts,deadline=deadline())


def test_repeat_install_remounts_after_reboot_and_verifies_again(review_registry):
    b=review_registry;binds=b['binds']
    assert len(binds.points)==1 and b['install']()==b['checkout'] and binds.calls==1
    binds.points.clear()  # a host reboot drops the bind mount
    assert b['install']()==b['checkout'] and binds.calls==2
    tree=b['root']/'checkouts'/b['checkout']['archive_sha256'][7:]/'tree'
    (tree/'run').chmod(0o755);(tree/'run').write_bytes(b'#!/bin/sh\nexit 1\n');(tree/'run').chmod(0o555)
    with pytest.raises(EngineUnavailable):b['install']()


def test_one_profile_serves_each_registered_edition_and_no_other(review_registry):
    b=review_registry;profile=b['profile']
    assert b['launch'](b['second'])['tools'].checkout!=b['launch'](b['result'])['tools'].checkout
    assert (Path(b['launch'](b['second'])['tools'].checkout)/'second.txt').read_bytes()==b'second\n'
    with pytest.raises(EngineUnavailable):b['launch'](b['base_commit'])  # never installed for review
    with pytest.raises(ValueError,match='review_edition_per_launch'):replace(profile,commit=b['result'])
    with pytest.raises(ValueError,match='review_edition_per_launch'):replace(profile,checkout_ref='checkout')
    with pytest.raises(ValueError,match='review_edition_per_launch'):replace(profile,profile_id='claude-subscription-research-v1')
    other=replace(profile,relay_ref='relay-2')  # a review profile carries no checkout of its own
    with pytest.raises(EngineUnavailable):r.register_profile(b['root'],other,deadline=deadline(),**dict(b['common'],checkout=b['checkout']))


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


def test_reviewer_installation_is_qualified_once_for_every_edition(review_registry):
    b=review_registry;root,profile=str(b['root']),b['profile']
    closure=RuntimeClosure(root,profile,'host-a','operator');assert closure.verify() is closure
    b['launch'](b['second']);assert closure.verify() is closure  # nothing about the seat changed
    with pytest.raises(RuntimeRefused):RuntimeClosure(root,profile,'other-host','operator').verify()


def test_crash_while_registering_is_finished_by_the_next_install(review_registry,monkeypatch):
    b=review_registry;raw,result=edition(b['root'],b['base'],{'third.txt':('100644',b'third\n')});real=r._immutable
    def torn(path,value):
        if path.parent.name!='editions':return real(path,value)
        path.write_bytes(b'{"schema":');raise OSError('synthetic power loss')
    monkeypatch.setattr(r,'_immutable',torn)
    with pytest.raises(OSError):b['install'](raw,result)
    assert r.review_edition(b['root'],'repo',result,deadline=deadline()) is None
    monkeypatch.setattr(r,'_immutable',real)
    assert b['install'](raw,result)==r.review_edition(b['root'],'repo',result,deadline=deadline())


def test_controller_start_remounts_every_edition_past_a_broken_one(review_registry):
    b=review_registry;binds=b['binds'];b['launch'](b['second']);binds.points.clear()
    (b['root']/'editions'/('0'*64+'.json')).write_bytes(b'broken')
    remount_editions(b['root'],binds=binds,deadline=deadline())
    assert len(binds.points)==2


def test_one_install_at_a_time(review_registry):
    import time
    b=review_registry
    with _installing(b['root'],deadline()):
        with pytest.raises(EngineUnavailable):
            with _installing(b['root'],time.monotonic()+.2):pass
    with _installing(b['root'],deadline()):pass


def test_readonly_bind_mounts_once_and_finishes_a_half_made_mount(tmp_path,monkeypatch):
    tree=tmp_path/'a tree';table=tmp_path/'mountinfo';calls=[]
    row=lambda options:f"9 1 0:1 /x {str(tree).replace(' ',chr(92)+'040')} {options} - ext4 /dev/x rw\n"
    binds=ReadOnlyBind();monkeypatch.setattr(binds,'TABLE',str(table))
    def mount(options,*paths,deadline):calls.append((options,paths));table.write_text(row('ro,nodev'))
    monkeypatch.setattr(binds,'_mount',mount)
    table.write_text("8 1 0:1 / / rw - ext4 /dev/x rw\n");binds.ensure(tree,deadline=deadline())
    binds.ensure(tree,deadline=deadline())
    assert calls==[('bind,ro,nodev,nosuid',(str(tree),str(tree)))]
    table.write_text(row('rw,nodev'));binds.ensure(tree,deadline=deadline())
    assert calls[1:]==[('remount,bind,ro,nodev,nosuid',(str(tree),))]
    table.write_text(row('ro')*2)
    with pytest.raises(EngineUnavailable):binds.ensure(tree,deadline=deadline())
