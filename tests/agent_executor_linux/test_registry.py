"""Local installer smoke; mount/kernel seams synthetic, never live qualification."""
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.docker_api import EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups


def deadline():return time.monotonic()+20


def replaced(path,make,*,tmp_path):
    """TEST ONLY: put another object at `path`, certainly with another inode. The old one still exists while the new
    one is made; unlinking first would let ext4 hand the same inode straight back, and the check would see no change."""
    new=tmp_path/('replacement-'+path.name);make(new);assert new.lstat().st_ino!=path.lstat().st_ino
    os.replace(new,path)


@pytest.fixture
def source(tmp_path):
    repo=tmp_path/'repo';repo.mkdir();env={**os.environ,'GIT_AUTHOR_NAME':'Fixture','GIT_AUTHOR_EMAIL':'fixture@invalid',
        'GIT_COMMITTER_NAME':'Fixture','GIT_COMMITTER_EMAIL':'fixture@invalid','GIT_CONFIG_GLOBAL':'/dev/null','GIT_CONFIG_NOSYSTEM':'1'}
    def git(*args,input=None):
        return subprocess.run(['/usr/bin/git','-C',str(repo),*args],input=input,env=env,check=True,capture_output=True).stdout
    git('init','-q');(repo/'tests').mkdir();(repo/'tests/credential_fixture.py').write_text('fixture = True\n')
    (repo/'run').write_text('#!/bin/sh\nexit 0\n');(repo/'run').chmod(0o755)
    (repo/'alias').symlink_to('tests')
    git('add','.');tree=git('write-tree').decode().strip();commit=git('commit-tree',tree,input=b'fixture\n').decode().strip()
    archive=tmp_path/'source.tar';archive.write_bytes(git('archive','--format=tar',commit));archive.chmod(0o600)
    root=tmp_path/'registry';root.mkdir(mode=0o700)
    return root,repo,commit,archive


def install(source):
    root,repo,commit,archive=source
    return r.install_checkout(root,repo,commit,archive,deadline=deadline(),omit_symlinks=('alias',))


def synthetic_mount(monkeypatch):
    mounts=r.ReadOnlyCheckoutMount()
    def proof(tree,deadline):
        return {'mount_id':1,'device':'0:1','root':'/fixture','point':str(tree),'filesystem':'ext4','source':'synthetic',
            'boot':'fixture-boot','tree_identity':r._identity(Path(tree).stat())}
    monkeypatch.setattr(mounts,'proof',proof)
    return mounts


def test_real_git_archive_installer_exact_projection_and_full_verification(source):
    checkout=install(source);root,repo,commit,archive=source
    tree,proof=r._verify_checkout(root,checkout,commit,deadline(),content=True)
    assert proof is None and not (tree/'alias').exists()
    assert (tree/'tests/credential_fixture.py').read_text()=='fixture = True\n'
    manifest=json.loads((tree.parent/'manifest.json').read_text())
    assert manifest['coverage']=='declared-projection' and set(manifest['projection']['omitted'])=={'alias'}
    assert manifest['files']['run']['executable']
    with pytest.raises(EngineUnavailable):install(source)


def test_symlink_omission_must_be_explicit(source):
    root,repo,commit,archive=source
    with pytest.raises(EngineUnavailable):r.install_checkout(root,repo,commit,archive,deadline=deadline())
    assert list((root/'checkouts').iterdir())==[]


def test_runtime_requires_real_mount_dependency_and_detects_same_size_write(source,monkeypatch):
    checkout=install(source);root,_,commit,_=source;mounts=synthetic_mount(monkeypatch)
    sealed=r.seal_checkout(root,checkout,mounts=mounts,deadline=deadline())
    tree,_=r._verify_checkout(root,sealed,commit,deadline(),mounts=mounts)
    with pytest.raises(EngineUnavailable):r._verify_checkout(root,sealed,commit,deadline())
    file=tree/'run';before=file.stat();file.chmod(0o644);file.write_text('#!/bin/sh\nexit 1\n');file.chmod(0o555)
    os.utime(file,ns=(before.st_atime_ns,before.st_mtime_ns))
    with pytest.raises(EngineUnavailable):r._verify_checkout(root,sealed,commit,deadline(),mounts=mounts)


def test_runtime_detects_added_file_even_with_original_directory_mtime(source,monkeypatch):
    checkout=install(source);root,_,commit,_=source;mounts=synthetic_mount(monkeypatch)
    tree=root/'checkouts'/checkout['archive_sha256'][7:]/'tree';before=tree.stat()
    tree.chmod(0o755);(tree/'surprise').write_text('unexpected');tree.chmod(0o555)
    os.utime(tree,ns=(before.st_atime_ns,before.st_mtime_ns))
    with pytest.raises(EngineUnavailable):r._verify_checkout(root,checkout,commit,deadline(),mounts=mounts)


@pytest.fixture
def registered(source,monkeypatch,tmp_path):
    root,_,commit,_=source;checkout=install(source);mounts=synthetic_mount(monkeypatch)
    # TEST ONLY root/GID observation seam. Actual production chown/type checks remain mandatory.
    owners={};real_stamp=r._gate_stamp
    monkeypatch.setattr(r,'_gate_chown',lambda path,gid:owners.update({path.lstat().st_ino:gid}))
    def gate_stamp(st,fifo=False):
        actual=real_stamp(st,fifo);return actual[:2]+(0,owners[st.st_ino])+actual[4:]
    monkeypatch.setattr(r,'_gate_stamp',gate_stamp)
    checkout=r.seal_checkout(root,checkout,mounts=mounts,deadline=deadline())
    monkeypatch.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root65531.
    r.register_worker(root,'worker',identity_ref='separate-worker-sign-in-receipt')
    def closure(value,kind='source'):
        source_root=tmp_path/str(uuid4());source_root.mkdir(mode=0o700)
        if kind=='source':
            for name in value['files']:
                data=('retained '+name).encode();(source_root/name).write_bytes(data);value['files'][name]=r.sha(data)
        raw=json.dumps(value,indent=2).encode();path=tmp_path/(str(uuid4())+'.json');path.write_bytes(raw);path.chmod(0o600)
        return r.install_closure(root,path,r.sha(raw),deadline=deadline(),kind=kind,source_root=source_root)
    code=closure({'files':{'code.py':'1'*64}});config=closure({'files':{'config.py':'2'*64}});relay=closure({'files':{'relay.py':'3'*64}})
    profile=Profile('principal','repo',commit,'sha256:'+'1'*64,'sha256:'+'2'*64,code,config,'sha256:'+'5'*64,'checkout','worker','relay')
    build=closure({'schema':'retained-executor-build/1','images':{'cli':profile.cli_image,'tools':profile.tools_image},
        'code_manifest':code,'config_manifest':config,'relay_manifest':relay,'relay_ref':profile.relay_ref,
        'checkout_projection_sha256':checkout['projection_sha256']},'build')
    kernel=LinuxCgroups();monkeypatch.setattr(kernel,'_boot',lambda:'fixture-boot');monkeypatch.setattr(kernel,'_mount',lambda relative:(1,'0:1'))
    monkeypatch.setattr(kernel,'_parent',lambda relative:(os.open(root,os.O_RDONLY|os.O_DIRECTORY),None))
    r.register_profile(root,profile,checkout=checkout,code_manifest=code,config_manifest=config,relay_manifest=relay,
        build_manifest=build,image_environments={'cli':['LANG=C.UTF-8'],'tools':['LANG=C.UTF-8']},network_id='9'*64,
        cgroup_parents={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'},kernel=kernel,deadline=deadline())
    intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',profile.profile_id,profile.digest,'repo',commit,'inspect',
        (datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
    store=Store(tmp_path/'store');plans={role:profile.spec(intent,'operator',role) for role in ('cli','tools')}
    row={'digest':intent.digest,'intent':asdict(intent),'operator':'operator','terminal':None,'stop':False,'ambiguous':False,
         'roles':{role:{'spec':plan,'id':None,'start':False,'create':True} for role,plan in plans.items()}}
    store.insert(intent.launch_id,row)
    registry=r.FilesystemRegistry(root=root,ownership=store,kernel=kernel,mounts=mounts)
    return registry,intent,plans


def test_complete_install_prepare_resolve_and_expired_stop_readback(registered):
    registry,intent,plans=registered
    with pytest.raises(FileNotFoundError):registry.resolve(plans['cli'],deadline=deadline())
    registry.prepare(plans['cli'],deadline=deadline())
    cli=registry.resolve(plans['cli'],deadline=deadline());tools=registry.resolve(plans['tools'],deadline=deadline())
    assert cli.auth_home.endswith('/workers/worker/home') and cli.brief_file.endswith('/brief.txt')
    assert Path(cli.brief_file).parent==Path(cli.relay_directory).parent
    assert tools.checkout.endswith('/tree')
    before=Path(cli.brief_file).stat().st_ino
    registry.prepare(plans['tools'],deadline=deadline())
    registry.ownership.update(intent.launch_id,lambda row:row.update(stop=True,until_wall=0,until_ns=0))
    assert registry.resolve(plans['cli'],deadline=deadline())==cli
    assert Path(cli.brief_file).stat().st_ino==before


def test_relay_holds_the_brief_mount_target_and_nothing_else(registered):
    # Docker cannot create /run/research/brief.txt inside the readonly relay bind.
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    cli=registry.resolve(plans['cli'],deadline=deadline());target=Path(cli.relay_directory)/'brief.txt'
    st=target.lstat();assert os.listdir(cli.relay_directory)==['brief.txt']
    assert st.st_size==0 and st.st_mode&0o777==0o444 and st.st_nlink==1
    target.chmod(0o644);target.write_bytes(b'x');target.chmod(0o444)
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())
    replaced(target,lambda new:new.touch(mode=0o444),tmp_path=registry.root.parent)  # a replacement inode is not the prepared one
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())
    target.unlink()
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())


def test_partial_preparation_never_repairs_missing_paths(registered):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    path=registry.root/'launches'/intent.launch_id/'brief.txt';path.unlink()
    with pytest.raises(FileNotFoundError):registry.prepare(plans['tools'],deadline=deadline())
    assert not path.exists()


def test_auth_content_is_not_read_and_home_substitution_refused(registered):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    home=registry.root/'workers/worker/home';(home/'auth.json').write_text('synthetic secret - no read permitted');(home/'auth.json').chmod(0)
    registry.resolve(plans['cli'],deadline=deadline())
    home.rename(home.parent/'old');home.mkdir(mode=0o700)
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())


def test_registered_manifest_tampering_refused(registered):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    closure=next((registry.root/'closures').glob('*.json'));closure.chmod(0o600);closure.write_bytes(b'{}');closure.chmod(0o400)
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())


def test_deadline_refuses_before_archive_or_git_access(source):
    root,repo,commit,archive=source
    with pytest.raises(EngineUnavailable):r.install_checkout(root,repo,commit,archive,deadline=time.monotonic()-1)


def test_same_boot_parent_replacement_and_boot_change_are_refused(registered,monkeypatch):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    monkeypatch.setattr(registry.kernel,'_boot',lambda:'different-boot')
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())


def test_symlink_archive_and_hardlinked_archive_are_refused(source):
    root,repo,commit,archive=source;alias=archive.parent/'archive-link';alias.symlink_to(archive)
    with pytest.raises(OSError):r.install_checkout(root,repo,commit,alias,deadline=deadline(),omit_symlinks=('alias',))
    alias.unlink();os.link(archive,alias)
    with pytest.raises(EngineUnavailable):install(source)


def test_archive_content_that_disagrees_with_git_blob_is_refused(source):
    root,repo,commit,archive=source
    data=archive.read_bytes();assert b'exit 0' in data;archive.write_bytes(data.replace(b'exit 0',b'exit 9',1))
    with pytest.raises(EngineUnavailable):install(source)
    assert list((root/'checkouts').iterdir())==[]


def test_no_automatic_preparation_after_allocation_has_container(registered):
    registry,intent,plans=registered
    registry.ownership.update(intent.launch_id,lambda row:row['roles']['cli'].update(id='a'*64))
    with pytest.raises(EngineUnavailable):registry.prepare(plans['tools'],deadline=deadline())
    assert list((registry.root/'launches').iterdir())==[]


def test_worker_auth_reference_exclusivity_is_explicit(registered,monkeypatch):
    registry,intent,plans=registered;row=registry.ownership.get(intent.launch_id)
    import copy
    other=copy.deepcopy(row);other['roles']['cli']['spec']['labels']['launch']=str(uuid4())
    monkeypatch.setattr(registry.ownership,'active',lambda:[row,other])
    with pytest.raises(EngineUnavailable):registry.prepare(plans['cli'],deadline=deadline())
    assert list((registry.root/'launches').iterdir())==[]


def test_retained_source_bytes_are_verified_not_only_manifest(registered):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    bundle=next((registry.root/'closures').glob('*.sources'));blob=next(bundle.iterdir())
    blob.chmod(0o600);blob.write_bytes(b'changed actual source');blob.chmod(0o400)
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())


def test_source_installer_refuses_manifest_without_actual_source(source):
    root,_,_,_=source;r.initialize(root);manifest=root/'manifest-input.json'
    raw=r.canonical({'files':{'code.py':'1'*64}});manifest.write_bytes(raw)
    with pytest.raises(EngineUnavailable):r.install_closure(root,manifest,r.sha(raw),deadline=deadline())


def test_gate_fifo_replacement_is_not_repaired(registered):
    registry,intent,plans=registered;registry.prepare(plans['cli'],deadline=deadline())
    launch=registry.root/'launches'/intent.launch_id;gate=launch/'gate-cli'
    path=gate/'release.fifo';path.unlink();path.write_bytes(b'not a fifo')
    with pytest.raises(EngineUnavailable):registry.resolve(plans['cli'],deadline=deadline())
    with pytest.raises(EngineUnavailable):registry.prepare(plans['cli'],deadline=deadline())
    assert path.is_file()
