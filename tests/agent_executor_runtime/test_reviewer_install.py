"""The reviewer seat's installer against a first installation made of real files.

Real: configuration loaders, registry, closures, profile, ownership store and
host file parser. Synthetic: cgroups, mounts and the worker uid (no root here).
Nothing signs in, starts a container or reaches a database.
"""
from dataclasses import asdict,replace
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from uuid import uuid4

import pytest
from core.mc_delegation_runner import container_backend as contracts,host as host_module
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.physical import LinuxCgroups,parent_relative
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_runtime import factory,reviewer_install as ri
from services.agent_executor_runtime.closure import QUALIFICATION_FILE,RuntimeClosure
from services.agent_executor_runtime.configuration import OPERATION,SCHEMA,TRANSPORT,RuntimeRefused,load
from tests.agent_executor_linux.test_build_registry import deadline,make_repo,unseal
from tests.agent_executor_linux.test_registry import install,synthetic_mount
from tests.mc_delegation_runner.test_host_runtime import host_doc

ROOT=Path(__file__).resolve().parents[2]
CGROUPS={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'}


def trusted_directory():
    """The loaders refuse any world-writable ancestor, the usual temp folder included."""
    return Path(tempfile.mkdtemp(prefix='.reviewer-install-test-',dir=ROOT)).resolve()


def synthetic_kernel(mp,root):
    kernel=LinuxCgroups();mp.setattr(kernel,'_boot',lambda:'fixture-boot');mp.setattr(kernel,'_mount',lambda relative:(1,'0:1'))
    mp.setattr(kernel,'_parent',lambda relative:(os.open(root,os.O_RDONLY|os.O_DIRECTORY),None));return kernel


def write(path,value,mode=0o400):
    path=Path(path);path.unlink(missing_ok=True)
    path.write_bytes(value if type(value) is bytes else json.dumps(value).encode());path.chmod(mode);return path


def first_installation(work,mp,*,repository='repo',source=None,shared=None,**document):
    """A researcher's installation, as the reviewer's installer finds it."""
    mp.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root 65531.
    source=source or make_repo(work);root,repo,commit,_=source;kernel=synthetic_kernel(mp,root)
    checkout=r.seal_checkout(root,install(source),mounts=synthetic_mount(mp),deadline=deadline())
    r.register_worker(root,'author',identity_ref='author-sign-in')
    def closure(value,kind='source',**sources):
        folder=work/('src-'+uuid4().hex);folder.mkdir(mode=0o700)
        if kind=='source':
            value={'files':{n.replace('__','.'):r.sha(d) for n,d in sources.items()}}
            for n,d in sources.items():write(folder/n.replace('__','.'),d)
        raw=r.canonical(value);path=write(folder/'manifest',raw)
        return r.install_closure(root,path,r.sha(raw),deadline=deadline(),kind=kind,source_root=folder)
    code=closure(None,code__py=b'code');relay=closure(None,relay__py=b'relay')
    ids=dict(host_id='first-host',operator_id='first-operator')
    profile=Profile('principal',repository,commit,'sha256:'+'1'*64,'sha256:'+'2'*64,code,'sha256:'+'4'*64,'sha256:'+'5'*64,
                    'checkout','author','relay')
    physical=dict(image_environments={'cli':['LANG=C.UTF-8'],'tools':['LANG=C.UTF-8']},network_id='9'*64,cgroup_parents=CGROUPS,relay_manifest=relay)
    facts=dict(physical,**ids,schema='executor-qualification-configuration/1',transport_ref=TRANSPORT,work_kind='task',operation=OPERATION,
        checkout_projection_sha256=checkout['projection_sha256'],profile={k:v for k,v in asdict(profile).items() if k!='config_digest'})
    config=closure(None,**{QUALIFICATION_FILE.replace('.','__'):r.canonical(facts)});profile=replace(profile,config_digest=config)
    build=closure(dict(schema='retained-executor-build/1',images={'cli':profile.cli_image,'tools':profile.tools_image},code_manifest=code,
        config_manifest=config,relay_manifest=relay,relay_ref='relay',checkout_projection_sha256=checkout['projection_sha256']),'build')
    r.register_profile(root,profile,checkout=checkout,code_manifest=code,config_manifest=config,build_manifest=build,kernel=kernel,
                       deadline=deadline(),**physical)
    etc,state=work/'etc',work/'first-state'
    for p in (etc,etc/'reviewer',state,*(state/n for n in ('ownership','evidence','streams','artifacts','workspace'))):p.mkdir(mode=0o700)
    Store(state/'ownership')
    if shared is None:
        journal=work/'canonical';(journal/'journal').mkdir(mode=0o700,parents=True);journal.chmod(0o700)
        shared={n:{} for n in ('policy','policy_authority','task_bindings')};shared['journal']=journal
    journal=shared.pop('journal');st=journal.stat()
    dsn=write(etc/'dsn',shared.pop('dsn','host=/nonexistent').encode())
    values=shared.pop('authority',{})
    authority=write(etc/'authority.json',values)
    host=host_doc(work,repo,host_id='first-host',principal='principal',roles=['worker'],effect_sink=None,clock_check='on',
        capabilities=[f'repo:{repository}','scope:research','actor:claude-code'],artifact_root=str(state/'artifacts'),workspace_root=str(state/'workspace'),
        authority={'endpoint_id':'dev-authority','dsn_file':str(dsn),'values':str(authority)})
    streams=dict(registry_directory=str(root),docker_socket=str(work/'docker.sock'),docker_api_version='1.44',
        ownership_directory=str(state/'ownership'),evidence_directory=str(state/'evidence'),state_directory=str(state/'streams'))
    files={n:write(etc/(n+'.json'),v) for n,v in dict(shared,host=host,profile=asdict(profile),streams=streams,
        executor_mappings=[],host_inventory={},qualifications=[]).items()};files['authority']=authority
    doc=dict(schema=SCHEMA,installation='installation',environment='dev',restore_epoch=str(uuid4()),principal='principal',data_scope='personal',
        **ids,database_dsn_file=str(dsn),journal={'path':str(journal),'device':st.st_dev,'inode':st.st_ino},operation=OPERATION,transport_ref=TRANSPORT,
        files={n:{'path':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest()} for n,p in files.items()},output_limit_bytes=65536,clock_bound_s=.1)
    write(etc/'first.json',dict(doc,**document))
    given=json.loads((Path(ri.__file__).parent/'reviewer.example.json').read_text());assert given['worker_identity_ref'] is None
    write(etc/'reviewer/reviewer.json',dict(given,worker_identity_ref='reviewer-sign-in'))
    paths=ri.Paths(str(etc/'first.json'),str(etc/'second.json'),str(etc/'streams-second.json'),str(etc/'reviewer'),str(work/'reviewer-state'))
    return paths,kernel,source


def signed_in(reviewer,uid=None):
    folder=reviewer._home()/'.claude';folder.mkdir(mode=0o700);return write(folder/'.credentials.json',b'never opened',0o600)


@pytest.fixture
def installation(monkeypatch):
    work=trusted_directory()
    try:
        paths,kernel,_=first_installation(work,monkeypatch);monkeypatch.setenv('HOME',str(work/'home')) # the controller's lock
        yield work,paths,lambda:ri.Reviewer(paths,kernel)
    finally:unseal(work);shutil.rmtree(work)


def second(paths,**files):
    """The reviewer's configuration as enroll writes it, without its database half."""
    f=Path(paths.files);doc=json.loads(Path(paths.first).read_bytes());g=json.loads((f/'reviewer.json').read_bytes())
    host=write(f/'host-fixture.json',ri.Reviewer(paths)._host(doc['files']['authority']['path']))
    own={'host':host,'profile':f/'profile.json','streams':Path(paths.streams),**files}
    doc.update(host_id=g['host_id'],operator_id=g['operator_id'])
    doc['files'].update({k:{'path':str(p),'sha256':hashlib.sha256(Path(p).read_bytes()).hexdigest()} for k,p in own.items()})
    return load(str(write(paths.config,doc)))


def test_seat_and_profile_come_from_the_first_installation_and_pass_the_runtime_checks(installation):
    work,paths,reviewer=installation
    with pytest.raises(Exception):reviewer().register()              # no seat yet
    home=Path(reviewer().seat()['home']);assert list(home.iterdir())==[]
    out=reviewer().register();first=load(paths.first);config=second(paths)
    profile,streams,_=factory.validate(config)                       # what `validate reviewer` runs
    assert profile.profile_id==contracts.REVIEW_PROFILE and profile.digest==out['profile_digest'] and profile.worker_auth_ref=='claude-reviewer'
    a=Profile(**first.json('profile'))
    assert all(getattr(a,k)==getattr(profile,k) for k in ('cli_image','tools_image','code_digest','egress_digest','relay_ref','repository_id','principal'))
    host=host_module.load(config.path('host'))
    assert contracts.REVIEW_CAPABILITY in host.capabilities and host.scopes()==('research',) and host.clock_check and host.host_id=='staging-reviewer'
    factory.separate(first,config)
    assert out['publisher_review_runner']['ownership_directory']==streams['ownership_directory']


def test_steps_repeat_without_changing_anything(installation):
    work,paths,reviewer=installation
    reviewer().seat();out=reviewer().register()
    def snapshot():return {p:(p.lstat().st_ino,p.lstat().st_mtime_ns) for p in work.rglob('*') if p.is_file() and 'ownership' not in p.name and p.suffix!='.lock'}
    before=snapshot();reviewer().seat();assert reviewer().register()==out and snapshot()==before


def cut_short(monkeypatch,step,at):
    """Stop the step at its nth write, with half of that file on disk. True while there was such a write."""
    real=r._immutable_bytes;count=[0]
    def torn(path,data,**k):
        count[0]+=1
        if count[0]!=at:return real(path,data,**k)
        Path(path).write_bytes(data[:len(data)//2]);Path(path).chmod(0o600);raise OSError('synthetic full disk')
    with monkeypatch.context() as mp:
        mp.setattr(r,'_immutable_bytes',torn)
        try:step()
        except OSError:pass
    return count[0]>=at


def test_register_finishes_after_a_write_cut_short_anywhere(monkeypatch):
    at=0;more=True
    while more:
        at+=1;work=trusted_directory()
        try:
            with monkeypatch.context() as mp:
                paths,kernel,_=first_installation(work,mp);mp.setenv('HOME',str(work/'home'));reviewer=lambda:ri.Reviewer(paths,kernel);reviewer().seat()
                more=cut_short(mp,lambda:reviewer().register(),at);reviewer().register();factory.validate(second(paths))
                assert len(json.loads((Path(paths.files)/'hosts.json').read_bytes()))==1
        finally:unseal(work);shutil.rmtree(work)
    assert at>8


def test_seat_finishes_after_a_stop_anywhere(installation,monkeypatch):
    work,paths,reviewer=installation;assert cut_short(monkeypatch,lambda:reviewer().seat(),1)
    Path(reviewer().seat()['home'])
    shutil.rmtree(work/'registry/workers/claude-reviewer');(work/'registry/workers/claude-reviewer').mkdir(mode=0o700) # before its home
    reviewer().seat();reviewer().register()


def test_register_again_follows_a_changed_first_installation(installation):
    work,paths,reviewer=installation;reviewer().seat();reviewer().register();doc=json.loads(Path(paths.first).read_bytes())
    path=Path(doc['files']['streams']['path']);write(path,dict(json.loads(path.read_bytes()),docker_api_version='1.45'))
    doc['files']['streams']['sha256']=hashlib.sha256(path.read_bytes()).hexdigest();write(paths.first,doc)
    reviewer().register();assert second(paths).json('streams')['docker_api_version']=='1.45'


def test_lost_ownership_store_is_never_recreated(installation):
    work,paths,reviewer=installation;reviewer().seat();(work/'reviewer-state/ownership/ownership.sqlite').unlink()
    for _ in range(2):
        for step in (lambda:reviewer().seat(),lambda:reviewer().sign_in_command(),lambda:reviewer().register()):
            with pytest.raises(RuntimeRefused,match='reviewer_ownership_missing'):step()
        (work/'reviewer-state/ownership/ownership.sqlite').touch(mode=0o600) # an empty file is a lost store too


@pytest.mark.parametrize('change,code',[(dict(worker_ref='author'),'reviewer_shares_sign_in'),
    (dict(worker_identity_ref='author-sign-in'),'reviewer_shares_sign_in'),(dict(host_id='first-host'),'reviewer_shares_identity'),
    (dict(operator_id='first-operator'),'reviewer_shares_identity'),(dict(worker_identity_ref=None),'reviewer_input'),(dict(extra='x'),'reviewer_input')])
def test_shared_or_unfilled_identity_is_refused_before_a_home_exists(installation,change,code):
    work,paths,reviewer=installation;path=Path(paths.files)/'reviewer.json';write(path,dict(json.loads(path.read_bytes()),**change))
    with pytest.raises(RuntimeRefused,match=code):reviewer().seat()
    assert [p.name for p in (work/'registry/workers').iterdir()]==['author']


def test_runtime_refuses_two_installations_that_share_anything(installation):
    work,paths,reviewer=installation;reviewer().seat();reviewer().register();first=load(paths.first);good=second(paths)
    def changed(name,**values):return second(paths,**{name:write(work/'etc'/('changed-'+name),dict(good.json(name),**values))})
    cases=[(changed('streams',**{k:first.json('streams')[k]}),'reviewer_shares_state') for k in ('ownership_directory','evidence_directory','state_directory')]
    cases+=[(changed('host',workspace_root=first.json('host')['workspace_root']+'/inside'),'reviewer_shares_state'),
            (changed('profile',worker_auth_ref='author'),'reviewer_shares_sign_in')]
    r.register_worker(work/'registry','twin',identity_ref='author-sign-in');cases.append((changed('profile',worker_auth_ref='twin'),'reviewer_shares_sign_in'))
    for config,code in cases:
        with pytest.raises(RuntimeRefused,match=code):factory.separate(first,config)
    with pytest.raises(RuntimeRefused,match='reviewer_profile'):factory.separate(first,first)
    for change,code in ((dict(host_id='first-host'),'reviewer_shares_identity'),(dict(operator_id='first-operator'),'reviewer_shares_identity'),
                        (dict(installation='other'),'reviewer_other_installation'),(dict(database_dsn_file='/other'),'reviewer_other_installation'),(dict(restore_epoch=str(uuid4())),'reviewer_other_installation')):
        with pytest.raises(RuntimeRefused,match=code):factory.separate(first,replace(good,document=dict(good.document,**change)))


def test_entrypoint_checks_separation_for_all_but_the_watchdog(monkeypatch):
    from services.agent_executor_operator import watchdog
    from services.agent_executor_runtime import __main__ as entry
    calls=[];monkeypatch.setattr(entry.sys,'platform','linux');monkeypatch.setattr(entry.os,'geteuid',lambda:0);monkeypatch.setattr(entry.signal,'signal',lambda *a:None)
    monkeypatch.setattr(entry,'load',lambda path:path);monkeypatch.setattr(entry,'separate',lambda a,b:calls.append((a,b)))
    monkeypatch.setattr(entry,'validate',lambda c:calls.append(c));monkeypatch.setattr(entry,'compose_watchdog',lambda c:c)
    monkeypatch.setattr(watchdog,'run',lambda operator,stopped:calls.append(operator))
    def controller(c):raise LookupError(c)
    monkeypatch.setattr(entry,'compose_controller',controller);pair=(entry.CONFIG,entry.REVIEWER_CONFIG)
    def run(*argv):
        calls.clear();monkeypatch.setattr(entry.sys,'argv',['x',*argv])
        try:entry.main()
        except LookupError:calls.append('controller')
        return list(calls)
    assert run('validate','reviewer')==[pair,pair[1]] and run('controller','reviewer')==[pair,'controller']
    assert run('watchdog','reviewer')==[pair[1]] and run('validate')==[pair[0]] and run('controller')==['controller']


def test_sign_in_is_interactive_into_the_new_home_only(installation):
    work,paths,reviewer=installation;reviewer().seat();command=reviewer().sign_in_command()
    mounts=[command[i+1] for i,x in enumerate(command) if x=='--mount']
    assert mounts==[f"type=bind,src={reviewer()._home()},dst=/work"] and command[-3:]==['sha256:'+'1'*64,'auth','login']
    assert 'HTTPS_PROXY=http://minimoi-exec-egress-proxy:3128' in command
    assert command[command.index('--network')+1]=='9'*64 and '--privileged' not in command
    assert command[1:4]==['--host','unix:///run/docker.sock','run']                             # this host's engine, never root's docker context
    assert not any('docker.sock' in x or 'TOKEN' in x or 'KEY' in x for x in command[3:])
    assert not reviewer().signed_in()
    path=signed_in(reviewer());assert reviewer().signed_in()
    os.link(path,work/'copy');assert not reviewer().signed_in()
    (work/'copy').unlink();assert reviewer().signed_in()
    path.parent.rename(work/'elsewhere');path.parent.symlink_to(work/'elsewhere');assert not reviewer().signed_in()


def test_evidence_must_be_recent_passed_and_about_this_runtime(installation):
    from datetime import datetime,timedelta,timezone
    work,paths,reviewer=installation;reviewer().seat();digest=reviewer().register()['runtime_digest'];signed_in(reviewer())
    now=datetime.now(timezone.utc);good=dict(schema=ri.Reviewer.EVIDENCE,runtime_digest=digest,observer='observer',observed_at=now.isoformat(),passed=True)
    for change,code in ((dict(passed=False),'reviewer_evidence'),(dict(runtime_digest='0'*64),'reviewer_evidence_other_runtime'),
                        (dict(observed_at=(now-timedelta(minutes=21)).isoformat()),'reviewer_evidence_old')):
        with pytest.raises(RuntimeRefused,match=code):reviewer().enroll('TK-x',str(write(work/'evidence.json',dict(good,**change))))
    assert not Path(paths.config).exists()


def test_units_run_the_reviewer_and_the_slices_the_profile_names():
    units=Path(ri.__file__).parent/'units';text={p.name:p.read_text() for p in units.iterdir()}
    for role,command in (('controller','agent_executor_runtime controller reviewer'),('watchdog','agent_executor_runtime watchdog reviewer'),
                         ('streams','stream-supervisor reviewer')):
        unit=text[f'minimoi-executor-reviewer-{role}.service'];assert re.search('^ExecStart=.*'+command+'$',unit,re.M)
        for named in re.findall(r'minimoi-[a-z-]+\.(?:service|slice)',unit):assert named in text and 'review' in named
    for name in ri.Reviewer.CGROUPS.values():assert name in text and parent_relative(name)
    assert not set(ri.Reviewer.CGROUPS.values())&set(CGROUPS.values())
    watchdog=text['minimoi-executor-reviewer-watchdog.service'];assert not re.search('^(PartOf|BindsTo)=',watchdog,re.M)
