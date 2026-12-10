"""Build launch registry: retained base, disk-image workspace, spool, CLI gate.

Mount, root ownership and kernel are synthetic seams here (the Mac test run is
not root and has no loop devices). The physical ext4 loop mount, owners and
container view are proven separately on staging. Nothing here qualifies a host.
"""
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent
from core.minimoi_actions.context import ActionContractError
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux import registry as r
from services.agent_executor_linux import build_workspace as bw
from services.agent_executor_linux.config import create_body,verify_container
from services.agent_executor_linux.docker_api import EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_build import preparation
from services.agent_executor_build.preparation import BuildPaths
from tests.agent_executor_linux.test_config import inspect_document
from tests.agent_executor_linux.test_registry import install,replaced,synthetic_mount

BUILD='claude-subscription-build-v1'


def deadline():return time.monotonic()+30


def git_env():
    return {**os.environ,'GIT_AUTHOR_NAME':'Fixture','GIT_AUTHOR_EMAIL':'fixture@invalid','GIT_COMMITTER_NAME':'Fixture',
            'GIT_COMMITTER_EMAIL':'fixture@invalid','GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1'}


def make_repo(tmp_path,extra=None):
    repo=tmp_path/'repo';repo.mkdir()
    def git(*args,input=None):
        return subprocess.run(['/usr/bin/git','-C',str(repo),*args],input=input,env=git_env(),check=True,capture_output=True).stdout
    git('init','-q');(repo/'tests').mkdir();(repo/'tests/credential_fixture.py').write_text('fixture = True\n')
    (repo/'run').write_text('#!/bin/sh\nexit 0\n');(repo/'run').chmod(0o755)
    (repo/'alias').symlink_to('tests')
    if extra:(repo/extra).write_text('legacy name\n')
    git('add','.');tree=git('write-tree').decode().strip();commit=git('commit-tree',tree,input=b'fixture\n').decode().strip()
    archive=tmp_path/'source.tar';archive.write_bytes(git('archive','--format=tar',commit));archive.chmod(0o600)
    root=tmp_path/'registry';root.mkdir(mode=0o700)
    return root,repo,commit,archive


class SyntheticImages:
    """TEST ONLY stand-in for fallocate/mkfs.ext4/mount -o loop/umount."""
    def __init__(self,owners):self.owners=owners;self.mounted={};self.calls=[];self.fail=None
    def create(self,image,*,deadline):
        self.calls.append('create')
        if self.fail=='create':raise OSError('synthetic mkfs failure')
        Path(image).write_bytes(b'synthetic ext4 image');os.chmod(image,0o600)
    def mount(self,image,point,*,deadline):
        self.calls.append('mount');self.mounted[str(point)]={'device':'7:0','filesystem':'ext4','source':'/dev/loop0'}
        self.owners[os.lstat(point).st_ino]=(bw.BUILD_UID,bw.BUILD_UID);(Path(point)/'lost+found').mkdir()
    def unmount(self,point,*,deadline):
        self.calls.append('unmount');self.mounted.pop(str(point))
        for child in Path(point).iterdir():
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
        self.owners.pop(os.lstat(point).st_ino,None)
    def proof(self,point,*,deadline):return self.mounted.get(str(point))


def owner_seam(monkeypatch,owners):
    """TEST ONLY: record intended root/65531/65532 owners instead of chown."""
    real_ident=bw._ident;real_stamp=r._gate_stamp;real_identity=preparation.identity
    def remap(values,st):
        uid,gid=owners.get(st.st_ino,(values[2],values[3]));return [values[0],values[1],uid,gid]+list(values[4:])
    monkeypatch.setattr(bw,'_owner',lambda path,uid,gid:owners.update({os.lstat(path).st_ino:(uid,gid)}))
    monkeypatch.setattr(bw,'_ident',lambda st,links=False:remap(real_ident(st,links),st))
    monkeypatch.setattr(r,'_gate_chown',lambda path,gid:owners.update({path.lstat().st_ino:(0,gid)}))
    monkeypatch.setattr(r,'_gate_stamp',lambda st,fifo=False:tuple(remap(list(real_stamp(st,fifo)),st)))
    monkeypatch.setattr(preparation,'identity',lambda st:tuple(remap(list(real_identity(st)),st)))


@pytest.fixture
def build_registry(tmp_path,monkeypatch):
    source=make_repo(tmp_path);root,repo,commit,_=source;owners={}
    owner_seam(monkeypatch,owners);mounts=synthetic_mount(monkeypatch)
    checkout=r.seal_checkout(root,install(source),mounts=mounts,deadline=deadline())
    monkeypatch.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root 65531.
    r.register_worker(root,'worker',identity_ref='separate-worker-sign-in-receipt')
    base=bw.capture_base(root,repo,commit,repository_id='repo',deadline=deadline())
    def closure(value,kind='source'):
        source_root=tmp_path/str(uuid4());source_root.mkdir(mode=0o700)
        if kind=='source':
            for name in value['files']:
                data=('retained '+name).encode();(source_root/name).write_bytes(data);value['files'][name]=r.sha(data)
        raw=json.dumps(value,indent=2).encode();path=tmp_path/(str(uuid4())+'.json');path.write_bytes(raw);path.chmod(0o600)
        return r.install_closure(root,path,r.sha(raw),deadline=deadline(),kind=kind,source_root=source_root)
    code=closure({'files':{'code.py':'1'*64}});config=closure({'files':{'config.py':'2'*64}});relay=closure({'files':{'relay.py':'3'*64}})
    profile=Profile('principal','repo',commit,'sha256:'+'1'*64,'sha256:'+'2'*64,code,config,'sha256:'+'5'*64,
                    'checkout','worker','relay',profile_id=BUILD)
    build=closure({'schema':'retained-executor-build/1','images':{'cli':profile.cli_image,'tools':profile.tools_image},
        'code_manifest':code,'config_manifest':config,'relay_manifest':relay,'relay_ref':profile.relay_ref,
        'checkout_projection_sha256':checkout['projection_sha256']},'build')
    kernel=LinuxCgroups();monkeypatch.setattr(kernel,'_boot',lambda:'fixture-boot');monkeypatch.setattr(kernel,'_mount',lambda relative:(1,'0:1'))
    monkeypatch.setattr(kernel,'_parent',lambda relative:(os.open(root,os.O_RDONLY|os.O_DIRECTORY),None))
    common=dict(checkout=checkout,code_manifest=code,config_manifest=config,relay_manifest=relay,build_manifest=build,
        image_environments={'cli':['LANG=C.UTF-8'],'tools':['LANG=C.UTF-8']},network_id='9'*64,
        cgroup_parents={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'},kernel=kernel)
    settings={'base':base,'tests':[['unit',['tests'],60]]}
    r.register_profile(root,profile,deadline=deadline(),build=settings,**common)
    intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',BUILD,profile.digest,'repo',commit,'build it',
        (datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
    store=Store(tmp_path/'store');plans={role:profile.spec(intent,'operator',role) for role in ('cli','tools')}
    row={'digest':intent.digest,'intent':asdict(intent),'operator':'operator','terminal':None,'stop':False,'ambiguous':False,
         'boot':'fixture-boot','roles':{role:{'spec':plan,'id':None,'start':False,'create':True} for role,plan in plans.items()}}
    store.insert(intent.launch_id,row)
    images=SyntheticImages(owners)
    registry=r.FilesystemRegistry(root=root,ownership=store,kernel=kernel,mounts=mounts,images=images)
    yield dict(registry=registry,intent=intent,plans=plans,images=images,owners=owners,root=root,repo=repo,
               commit=commit,base=base,profile=profile,common=common,settings=settings)
    unseal(tmp_path)


def unseal(path):
    """Sealed readonly bases would otherwise outlive pytest's temp cleanup."""
    for current,dirs,files in os.walk(path):
        for name in dirs:
            full=os.path.join(current,name)
            if not os.path.islink(full):os.chmod(full,0o700)


def test_capture_refuses_a_tree_name_the_publisher_does_not_accept(tmp_path):
    # The real repository holds such names today (14 legacy German data files).
    root,repo,commit,_=make_repo(tmp_path,extra='Persona: Klaus.csv');r.initialize(root)
    with pytest.raises(ActionContractError,match='publisher_delta_path'):
        bw.capture_base(root,repo,commit,repository_id='repo',deadline=deadline())
    assert [p.name for p in (root/'bases').iterdir() if not p.name.startswith('.capture-')]==[]
    unseal(tmp_path)


def test_prepare_allocates_mounted_workspace_spool_config_and_cli_gate(build_registry):
    b=build_registry;registry,plans,images=b['registry'],b['plans'],b['images']
    registry.prepare(plans['tools'],deadline=deadline())
    assert images.calls==['create','mount']
    tools=registry.resolve(plans['tools'],deadline=deadline());cli=registry.resolve(plans['cli'],deadline=deadline())
    paths=tools.build
    assert type(paths) is BuildPaths and cli.build==paths and paths.checked() is paths
    launch=Path(paths.workspace).parent
    assert set(os.listdir(launch))=={'relay','brief.txt','launch.json','gate-cli','gate-tools'}|bw.LAUNCH_ENTRIES
    assert os.listdir(paths.workspace)==[]  # lost+found removed before identity is recorded
    assert os.listdir(paths.control)==['ready.json'] and Path(paths.control,'ready.json').stat().st_size==0
    config=json.loads(Path(paths.config_directory,'build.json').read_bytes())
    assert config['ready']==json.loads(paths.expected_ready_json)
    assert config['ready']['base_commit']==b['commit'] and config['tests']==[['unit',['tests'],60]]
    assert config['symlinks']==[['alias','tests']]
    assert hashlib.sha256(Path(paths.config_directory,'build.json').read_bytes()).hexdigest()==paths.configuration_sha256
    assert preparation.ready(paths) is None  # empty spool is not a receipt


def test_create_body_mounts_only_the_build_paths(build_registry):
    b=build_registry;registry,plans=b['registry'],b['plans']
    registry.prepare(plans['cli'],deadline=deadline())
    tools=registry.resolve(plans['tools'],deadline=deadline());cli=registry.resolve(plans['cli'],deadline=deadline())
    t=create_body(tools);c=create_body(cli);paths=tools.build
    mounts={m['Target']:(m['Source'],m['ReadOnly']) for m in t['HostConfig']['Mounts']}
    assert mounts=={'/workspace':(paths.workspace,False),'/run/build':(paths.control,False),
                    '/run/build-base':(paths.base_tree,True),'/run/build-config':(paths.config_directory,True),
                    '/run/executor-start':(tools.gate_directory,True)}
    assert '/checkout' not in mounts
    assert t['Entrypoint']==['/opt/executor-tools/build-tools-gated-entrypoint']
    assert t['HostConfig']['Memory']==t['HostConfig']['MemorySwap']==2147483648
    cmounts={m['Target']:(m['Source'],m['ReadOnly']) for m in c['HostConfig']['Mounts']}
    assert cmounts['/run/build-start']==(paths.gate_directory,True) and '/workspace' not in cmounts
    assert c['Entrypoint']==['/opt/executor-tools/build-cli-gated-entrypoint'] and c['HostConfig']['Memory']==536870912
    for resolved,cid in ((tools,'b'*64),(cli,'a'*64)):
        doc=inspect_document(resolved,cid);assert verify_container(doc,resolved,cid)==resolved.plan
        doc['Mounts']=[m for m in doc['Mounts'] if m['Destination'] not in ('/workspace','/run/build-start')]
        doc['HostConfig']['Mounts']=[m for m in doc['HostConfig']['Mounts'] if m['Target'] not in ('/workspace','/run/build-start')]
        with pytest.raises(EngineUnavailable):verify_container(doc,resolved,cid)


def test_readiness_is_exact_bytes_once_and_spool_replacement_is_refused(build_registry):
    b=build_registry;registry,plans=b['registry'],b['plans']
    registry.prepare(plans['tools'],deadline=deadline());paths=registry.resolve(plans['tools'],deadline=deadline()).build
    spool=Path(paths.control,'ready.json')
    spool.write_bytes(b'{"schema":"minimoi.build-ready/1"}')
    with pytest.raises(ValueError,match='build_readiness_mismatch'):preparation.ready(paths)
    spool.write_bytes(paths.expected_ready_json.encode())
    assert preparation.ready(paths)==hashlib.sha256(paths.expected_ready_json.encode()).hexdigest()
    # Same bytes in a replacement file (new inode) are not the original spool.
    data=spool.read_bytes()
    replaced(spool,lambda new:(new.write_bytes(data),os.chmod(new,0o600)),tmp_path=registry.root.parent)
    b['owners'][spool.stat().st_ino]=(bw.BUILD_UID,bw.BUILD_UID)
    with pytest.raises(EngineUnavailable):registry.resolve(plans['tools'],deadline=deadline())
    with pytest.raises(ValueError):preparation.ready(paths)


@pytest.mark.parametrize('change',['unmounted','extra_control_file','config_edited','gate_replaced'])
def test_changed_physical_preparation_fails_closed(build_registry,change):
    b=build_registry;registry,plans,images=b['registry'],b['plans'],b['images']
    registry.prepare(plans['tools'],deadline=deadline());paths=registry.resolve(plans['tools'],deadline=deadline()).build
    if change=='unmounted':images.mounted.clear()
    elif change=='extra_control_file':Path(paths.control,'ready.json.tmp').write_bytes(b'')
    elif change=='config_edited':
        os.chmod(paths.config_directory,0o755);target=Path(paths.config_directory,'build.json')
        os.chmod(target,0o644);target.write_bytes(target.read_bytes().replace(b'"unit"',b'"unix"'));os.chmod(target,0o444)
    else:
        gate=Path(paths.gate_directory,'release.fifo')
        replaced(gate,lambda new:os.mkfifo(new,0o640),tmp_path=registry.root.parent)
        b['owners'][gate.stat().st_ino]=(0,65531)
    for plan in plans.values():
        with pytest.raises(EngineUnavailable):registry.resolve(plan,deadline=deadline())


def test_partial_preparation_is_never_repaired(build_registry):
    b=build_registry;registry,plans,images=b['registry'],b['plans'],b['images'];images.fail='create'
    with pytest.raises(OSError):registry.prepare(plans['tools'],deadline=deadline())
    images.fail=None
    with pytest.raises((EngineUnavailable,FileNotFoundError)):registry.prepare(plans['tools'],deadline=deadline())
    assert images.calls==['create']


def test_discard_only_after_terminal_then_resolves_released(build_registry):
    b=build_registry;registry,plans,images,intent=b['registry'],b['plans'],b['images'],b['intent']
    registry.prepare(plans['tools'],deadline=deadline());paths=registry.resolve(plans['tools'],deadline=deadline()).build
    Path(paths.workspace,'partial.py').write_text('kept until discard\n')
    with pytest.raises(EngineUnavailable):registry.discard_build_workspace(intent.launch_id,reason='accepted',deadline=deadline())
    with pytest.raises(EngineUnavailable):registry.discard_build_workspace(intent.launch_id,reason='interrupted',deadline=deadline())
    assert Path(paths.workspace,'partial.py').exists() and images.proof(paths.workspace,deadline=deadline())
    registry.ownership.update(intent.launch_id,lambda row:row.update(terminal='synthetic-terminal'))
    registry.discard_build_workspace(intent.launch_id,reason='accepted',deadline=deadline())
    launch=Path(paths.workspace).parent
    assert not (launch/'workspace.img').exists() and images.proof(paths.workspace,deadline=deadline()) is None
    assert json.loads((launch/'released.json').read_bytes())['reason']=='accepted'
    assert registry.resolve(plans['tools'],deadline=deadline()).build.workspace==paths.workspace
    registry.discard_build_workspace(intent.launch_id,reason='accepted',deadline=deadline())  # resumable
    assert images.calls==['create','mount','unmount']


def test_interrupted_discard_needs_a_reboot_and_no_mount(build_registry,monkeypatch):
    b=build_registry;registry,plans,images,intent=b['registry'],b['plans'],b['images'],b['intent']
    registry.prepare(plans['tools'],deadline=deadline())
    monkeypatch.setattr(registry.kernel,'_boot',lambda:'after-reboot')
    with pytest.raises(EngineUnavailable):registry.discard_build_workspace(intent.launch_id,reason='interrupted',deadline=deadline())
    images.mounted.clear()  # a reboot drops the loop mount; the image stays
    with pytest.raises(EngineUnavailable):registry.resolve(plans['tools'],deadline=deadline())
    registry.discard_build_workspace(intent.launch_id,reason='interrupted',deadline=deadline())
    launch=registry.root/'launches'/intent.launch_id
    assert not (launch/'workspace.img').exists() and 'unmount' not in images.calls


def test_build_profile_requires_its_exact_registered_base(build_registry):
    b=build_registry;root,profile,common=b['root'],b['profile'],b['common']
    fields=[getattr(profile,f) for f in ('principal','repository_id','commit','cli_image','tools_image',
        'code_digest','config_digest','egress_digest')]
    other=Profile(*fields,'checkout2','worker','relay',profile_id=BUILD)
    with pytest.raises(EngineUnavailable):r.register_profile(root,other,deadline=deadline(),**common)
    assert r.register_profile(root,other,deadline=deadline(),build=b['settings'],**common)==other.digest
    research=Profile(*fields,'checkout3','worker','relay')
    with pytest.raises(EngineUnavailable):r.register_profile(root,research,deadline=deadline(),build=b['settings'],**common)
    assert r.register_profile(root,research,deadline=deadline(),**common)==research.digest
    wrong=Profile(profile.principal,profile.repository_id,'f'*40,*fields[3:],'checkout4','worker','relay',profile_id=BUILD)
    with pytest.raises(EngineUnavailable):bw.build_settings(root,wrong,b['settings'],deadline=deadline())
    with pytest.raises(Exception):bw.build_settings(root,profile,{'base':b['base'],'tests':[['bad name!',['tests'],60]]},deadline=deadline())
    tree=root/'bases'/b['base']/'tree';os.chmod(tree,0o755)
    with pytest.raises(EngineUnavailable):bw.registered_base(root,b['base'],deadline=deadline())
