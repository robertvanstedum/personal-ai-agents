"""The research executor's installer, from an empty host to a registered installation.

Real: every file, the image assembler, git, registry, closures, profile, ownership
store and the runtime's own checks of the result, and the reviewer's installer on
top of it. Synthetic: the container engine's answers, cgroups, mounts and the
worker uid (no root, Linux or Docker here). Nothing signs in or starts.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch
from uuid import uuid4

import pytest
from core.mc_delegation_runner import host as host_module
from core.mc_tools.policy import digest_of
from services.agent_executor_linux import registry as r,review_checkout as rc
from services.agent_executor_linux.config import approved_environment
from services.agent_executor_linux.docker_api import EngineUnavailable
from services.agent_executor_linux.physical import parent_relative
from services.agent_executor_operator.profile import Profile
from services.agent_executor_relay import entrypoint
from services.agent_executor_runtime import executor_install as ei,factory,readiness,reviewer_install as ri
from services.agent_executor_runtime.configuration import RuntimeRefused,load
from tests.agent_executor_linux.test_build_registry import make_repo,unseal
from tests.agent_executor_linux.test_registry import synthetic_mount
from tests.agent_executor_runtime.test_reviewer_install import cut_short,second,signed_in,synthetic_kernel,trusted_directory,write
from tests.mc_delegation_runner.test_host_runtime import HOSTS,VALUES
from tests.partnership import synth

ROOT=Path(__file__).resolve().parents[2]
PYTHON,CLAUDE='a'*64,b'synthetic claude binary'
PROXY_IMAGE='sha256:'+'7'*64;BASE='python@sha256:'+'1'*64


class Engine:
    """TEST ONLY: what `docker` prints. An image's id follows from its build context."""
    def __init__(self):
        self.calls,self.images,self.change=[],{},{};self.running=True;self.network_id='9'*64;self.bases={BASE:[BASE]};self.enterable=True
        self.service_code,self.service_env={},{}
        self.python=PYTHON;self.environment=['PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin','PYTHON_VERSION=3.14.1']
    def __call__(self,*args,timeout=30):
        self.calls.append(args);out=getattr(self,args[0])(*args[1:])
        return out if type(out) is bytes else json.dumps(out).encode()
    def build(self,*args):
        assert '--pull=false' in args and '--network=none' in args
        context=Path(args[-1]);role=context.name;text=(context/'Dockerfile').read_text();assert '@sha256:' in text and 'ARG' not in text
        digest=hashlib.sha256(b''.join(hashlib.sha256(p.read_bytes()).digest() for p in sorted(context.rglob('*')) if p.is_file())).hexdigest()
        self.images['sha256:'+digest]=role,hashlib.sha256((context/'retained/claude').read_bytes()).hexdigest() if role=='cli' else None
        Path(args[args.index('--iidfile')+1]).write_text('sha256:'+digest);return b''
    def image(self,verb,identity):
        if '@' in identity:
            if identity not in self.bases:raise subprocess.CalledProcessError(1,'docker')
            return [dict(Id='sha256:'+'6'*64,RepoDigests=self.bases[identity])]
        role=self.images[identity][0];uid=65531 if role=='cli' else 65532
        return [dict(Id=identity,Config=dict(dict(User=f'{uid}:{uid}',Entrypoint=[f'/opt/executor-tools/{role}-gated-entrypoint'],Cmd=None,
            WorkingDir='/work',Env=self.environment),**self.change.get('image',{})))]
    def run(self,*args):
        assert '--pull=never' in args and '--network=none' in args
        if '-c' in args:
            if not self.enterable:raise subprocess.CalledProcessError(1,'docker')
            return b''
        identity=next(a for a in args if a in self.images);paths=args[args.index(identity)+1:]
        return ''.join(f"{self.python if p.endswith('python3') else self.images[identity][1]}  {p}\n" for p in paths).encode()
    def network(self,verb,name):
        if not self.running:raise subprocess.CalledProcessError(1,'docker')
        return [dict(dict(Id=self.network_id,Driver='bridge',Internal=True,EnableIPv6=False,Options={'com.docker.network.bridge.inhibit_ipv4':'true'}),**self.change.get('network',{}))]
    def container(self,verb,name,*to):
        if verb=='cp':
            service,path=name.split(':');out=io.BytesIO();data=self.service_code.get(service,{}).get(path)
            if data is None:raise subprocess.CalledProcessError(1,'docker')
            with tarfile.open(fileobj=out,mode='w') as tar:
                info=tarfile.TarInfo(Path(path).name);info.size=len(data);tar.addfile(info,io.BytesIO(data))
            return out.getvalue()
        if name in self.service_code:return [dict(Image='sha256:'+hashlib.sha256(name.encode()).hexdigest(),Config={'WorkingDir':'/app'})]
        if name!=ei.PROXY:raise subprocess.CalledProcessError(1,'docker')
        doc=dict(Image=PROXY_IMAGE,State={'Running':self.running},Mounts=[],HostConfig={'Privileged':False,'PortBindings':{},'ReadonlyRootfs':True,'CapAdd':None,
            'CapDrop':['ALL'],'SecurityOpt':['no-new-privileges:true']},
            NetworkSettings={'Networks':{ei.NETWORK:{'NetworkID':self.network_id},'minimoi-exec-egress-out':{}}},
            Config={'Entrypoint':ei.PROXY_COMMAND,'Cmd':None,'Env':['A=b','EGRESS_ALLOW='+','.join(ei.EGRESS_HOSTS)]})
        for key,value in self.change.get('proxy',{}).items():doc[key]=dict(doc[key],**value) if type(value) is dict else value
        return [doc]
    def exec(self,service,program,flag,code):
        # Really run, with the settings of that service and nothing else.
        if service not in self.service_env:raise subprocess.CalledProcessError(1,'docker')
        assert (program,flag)==('python','-c');return subprocess.run([sys.executable,'-c',code],env=self.service_env[service],capture_output=True,check=True).stdout
    def version(self,*a):return b'1.44 1.24\n'
    def info(self,*a):return b'systemd 2\n'


class Binds:
    def __init__(self):self.trees=[]
    def ensure(self,tree,*,deadline):self.trees.append(str(tree))


def policy():
    raw=(ROOT/'services/mc_operations/policy/mc-policy.example.json').read_bytes();doc=json.loads(raw)
    return raw,dict(schema='mc-policy-authority/1',revision=doc['revision'],digest=digest_of(doc),approved_by='fixture',approved_at='2026-01-01T00:00:00Z',ref='fixture')


def digest_once(mp):
    """This checkout does not change while a test runs; reading all of it at every step is only slow."""
    real,kept=host_module.tree_digest,{}
    def digest(top):
        if Path(top).parent!=ROOT:return real(top)
        if top not in kept:kept[top]=real(top)
        return kept[top]
    mp.setattr(host_module,'tree_digest',digest);return digest


class Host:
    """An empty host with the code in place and the operator's files filled in."""
    def __init__(self,work,mp,*,repository='repo',source=None,journal_root=None,**given):
        self.work,self.mp=work,mp;self.digest=digest_once(mp);mp.setattr(ei,'LIMIT_S',60) # a busy test machine is not the subject; see the test of pace
        mp.setattr(r,'WORKER_UID',os.geteuid());mp.setenv('HOME',str(work/'home'))
        source=source or make_repo(work);_,self.repo,self.commit,_=source
        self.etc,self.files=work/'etc',work/'etc/executor'
        for p in (self.etc,self.files,self.etc/'reviewer'):p.mkdir(mode=0o700)
        self.journal=journal_root or work/'canonical'
        if not self.journal.exists():(self.journal/'journal').mkdir(mode=0o700,parents=True);self.journal.chmod(0o700)
        example=json.loads((ROOT/'services/agent_executor_runtime/executor.example.json').read_text())
        self.given=dict(dict(example,installation='installation',restore_epoch=str(uuid4()),principal='principal',worker_identity_ref='author-sign-in',
            repository_id=repository,commit=self.commit,mirror=str(self.repo),journal=str(self.journal)),**given)
        self.put('executor.json',self.given)
        raw,approved=policy();self.put('policy.json',raw);self.put('policy-authority.json',approved)
        self.put('authority.json',dict(VALUES,hosts=HOSTS));self.put('database.dsn',b'host=/nonexistent')
        with patch.object(synth,'Bindings',list):self.put('task-bindings.json',synth.bindings('dev'))
        self.claude=write(work/'claude',CLAUDE,0o500)
        self.put('pins.json',dict(cli_base=BASE,tools_base=BASE,claude_sha256=hashlib.sha256(CLAUDE).hexdigest(),
            cli_python_sha256=PYTHON,tools_python_sha256=PYTHON))
        self.paths=ei.Paths(str(self.etc/'runtime.json'),str(self.etc/'streams.json'),str(self.files),str(work/'var/executor'),str(ROOT),sys.prefix,str(ROOT),str(work/'docker.sock'))
        self.engine,self.binds=Engine(),Binds();self.kernel=synthetic_kernel(mp,work);self.mounts=synthetic_mount(mp)
    def put(self,name,value):return write(self.files/name,value)
    def executor(self):return ei.Executor(self.paths,self.kernel,docker=self.engine,binds=self.binds,mounts=self.mounts)
    def install(self):
        self.executor().prepare();self.executor().images(str(self.claude));return self.executor().register()
    def check(self,**k):
        meminfo=write(self.work/'meminfo',b'MemAvailable: 4194304 kB\nSwapTotal: 100 kB\nSwapFree: 100 kB\n',0o600)
        found=readiness.Check(self.paths,docker=self.engine,kernel=self.kernel,mounts=self.mounts,**dict(dict(meminfo=str(meminfo)),**k))
        return {row['check']:(row['state'],row['detail']) for row in found.report()}


@pytest.fixture
def host(monkeypatch):
    work=trusted_directory()
    try:yield Host(work,monkeypatch)
    finally:unseal(work);shutil.rmtree(work)


def test_empty_host_to_a_registered_installation_the_runtime_accepts(host):
    home=Path(host.executor().prepare()['home']);assert list(home.iterdir())==[]
    with pytest.raises(RuntimeRefused,match='executor_images_missing'):host.executor().register()
    host.executor().images(str(host.claude));out=host.executor().register()
    config=load(host.paths.config);profile,streams,_=factory.validate(config)                 # what `validate` runs
    assert profile.digest==out['profile_digest'] and out['enrolled'] is False and config.json('executor_mappings')==[]
    assert (profile.commit,profile.repository_id,profile.worker_auth_ref)==(host.commit,'repo','claude-code')
    parsed=host_module.load(config.path('host'))
    assert set(parsed.roles)=={'worker'} and parsed.actors()==('claude-code',) and parsed.scopes()==('research',) and parsed.clock_check
    assert host_module.interpreter_problems(parsed)==[] and str(parsed.authority.values)==config.path('authority')
    registered=r._profile(Path(streams['registry_directory']),profile.digest,r.time.monotonic()+5)
    tree=Path(streams['registry_directory'])/'checkouts'/registered['checkout']['archive_sha256'][7:]/'tree'
    assert host.binds.trees==[str(tree)] and (tree/'run').exists() and registered['network_id']=='9'*64
    assert not [p.name for p in Path(host.paths.state).iterdir() if p.name.startswith('.')]    # no work folders left
    assert all(path.stat().st_mode&0o077==0 for path in host.etc.rglob('*'))


def test_retained_code_is_the_host_half_and_exactly_what_went_into_the_images(host):
    host.install();profile=Profile(**load(host.paths.config).json('profile'))
    kept=host.executor().root/'closures'/(profile.code_digest[7:]+'.sources');(only,)=kept.iterdir()      # one file: see pace
    files=json.loads(only.read_bytes())
    assert files['image/cli/relay/entrypoint.py']==(ROOT/'services/agent_executor_relay/entrypoint.py').read_text()
    for name in ('runtime/factory.py','linux/adapter.py','streams/stream-supervisor','barrier/host.py','operator/store.py'):
        assert files['host/services/agent_executor_'+name]==(ROOT/('services/agent_executor_'+name)).read_text()
    assert 'image/SOURCE_MANIFEST.json' in files and not any('retained/claude' in n or 'evidence' in n or n.endswith('.pyc') for n in files)


def test_reviewer_installs_on_top_of_it(host):
    host.install();write(host.etc/'reviewer/reviewer.json',dict(json.loads((ROOT/'services/agent_executor_runtime/reviewer.example.json').read_text()),worker_identity_ref='reviewer-sign-in'))
    paths=ri.Paths(host.paths.config,str(host.etc/'second.json'),str(host.etc/'streams-second.json'),str(host.etc/'reviewer'),str(host.work/'var/reviewer'))
    reviewer=lambda:ri.Reviewer(paths,host.kernel);reviewer().seat();reviewer().register();config=second(paths)
    factory.validate(config);factory.separate(load(host.paths.config),config)
    assert reviewer().sign_in_command()[-3]==Profile(**config.json('profile')).cli_image


def snapshot(host):
    return {p:(p.lstat().st_ino,p.lstat().st_mtime_ns) for top in (host.etc,Path(host.paths.state)) for p in top.rglob('*')
            if p.is_file() and 'ownership' not in p.name and p.suffix!='.lock'}


def test_steps_repeat_without_changing_anything(host):
    out=host.install();before=snapshot(host);assert host.install()==out and snapshot(host)==before


def test_every_step_finishes_after_a_write_cut_short_anywhere(monkeypatch):
    for step in ('prepare','images','register'):
        at=0;more=True
        while more:
            at+=1;work=trusted_directory()
            try:
                with monkeypatch.context() as mp:
                    host=Host(work,mp)
                    if step!='prepare':host.executor().prepare()
                    if step=='register':host.executor().images(str(host.claude))
                    run=lambda:getattr(host.executor(),step)(*([str(host.claude)] if step=='images' else []))
                    more=cut_short(mp,run,at);host.install();factory.validate(load(host.paths.config))
                    assert not host.executor().shared.json('executor_mappings')
            finally:unseal(work);shutil.rmtree(work)
        assert at>{'prepare':1,'images':3,'register':15}[step]


def test_register_again_follows_changed_settings_and_ends_the_enrollment(host):
    first=host.install();doc=json.loads(Path(host.paths.config).read_bytes());enrolled=write(host.etc/'mappings.json',[{'task_id':'TK-x'}])
    doc['files']['executor_mappings']={'path':str(enrolled),'sha256':hashlib.sha256(enrolled.read_bytes()).hexdigest()};write(host.paths.config,doc)
    assert host.executor().register()['enrolled'] is True                                       # nothing changed: it stays
    host.put('executor.json',dict(host.given,docker_api_version='1.43'));out=host.executor().register()
    assert out['enrolled'] is False and out['profile_digest']==first['profile_digest'] and load(host.paths.config).json('streams')['docker_api_version']=='1.43'


def test_changed_input_counts_from_the_next_register(host):
    host.install();signed_in(host.executor());old=load(host.paths.config).contents['authority']
    new=host.put('authority.json',dict(VALUES,hosts=dict(HOSTS,contact_interval_s=2))).read_bytes()
    assert load(host.paths.config).contents['authority']==old!=new and host.check()['installed']==('next','the files have changed: run register')
    host.executor().register();factory.validate(load(host.paths.config))
    assert load(host.paths.config).contents['authority']==new and host.check()['installed'][0]=='ok'


def test_a_register_stopped_or_refused_anywhere_leaves_the_configuration_in_use(monkeypatch):
    at=0;more=True
    while more:
        at+=1;work=trusted_directory()
        try:
            with monkeypatch.context() as mp:
                host=Host(work,mp);host.install();host.put('authority.json',dict(VALUES,hosts=dict(HOSTS,contact_interval_s=2)))
                host.put('executor.json',dict(host.given,docker_api_version='1.43'))
                if at==1:
                    before=Path(host.paths.config).read_bytes()
                    with patch.object(ei,'validate',side_effect=RuntimeRefused('synthetic')),pytest.raises(RuntimeRefused,match='synthetic'):host.executor().register()
                    assert Path(host.paths.config).read_bytes()==before
                more=cut_short(mp,host.executor().register,at);factory.validate(load(host.paths.config));factory.validate(host.executor().shared)
                host.executor().register();assert load(host.paths.config).json('streams')['docker_api_version']=='1.43'
        finally:unseal(work);shutil.rmtree(work)
    assert at>10


@pytest.mark.parametrize('name,change',[('executor.json',dict(docker_api_version='1.43')),('authority.json',dict(hosts=dict(HOSTS,contact_interval_s=2)))])
def test_an_abandoned_registration_never_stays_live(host,name,change):
    host.install();signed_in(host.executor());first=Path(host.paths.config).read_bytes();real=ei.put;was=json.loads((host.files/name).read_bytes())
    class Killed(BaseException):pass
    def killed(path,data):
        if Path(path).name=='runtime.json' and Path(path).parent==host.files:raise Killed
        real(path,data)
    host.put(name,dict(was,**change))
    with patch.object(ei,'put',killed),pytest.raises(Killed):host.executor().register()
    assert Path(host.paths.config).read_bytes()!=first
    host.put(name,was);assert host.check()['installed']==('next','register was not finished: run register')
    host.executor().register();assert Path(host.paths.config).read_bytes()==first and host.check()['installed'][0]=='ok'
    Path(host.paths.streams).unlink();assert host.check()['installed'][0]=='next'
    host.executor().register();assert host.check()['installed'][0]=='ok'


def test_check_asks_for_register_after_new_images_or_network_and_for_the_mount_after_a_reboot(host):
    host.install();signed_in(host.executor());said=lambda:host.check()['installed']
    with patch.object(host.mounts,'proof',side_effect=ValueError('synthetic')):assert said()[0]=='next' and 'not mounted' in said()[1]
    host.engine.network_id='8'*64;assert said()==('next','the restricted network or proxy is another one now: run register')
    host.executor().register();assert said()[0]=='ok'
    host.claude.unlink();write(host.claude,CLAUDE+b'2',0o500)
    host.put('pins.json',dict(json.loads((host.files/'pins.json').read_bytes()),claude_sha256=hashlib.sha256(CLAUDE+b'2').hexdigest()))
    host.executor().images(str(host.claude));assert said()==('next','the images were built again: run register')
    host.executor().register();assert said()[0]=='ok'


def test_folders_of_a_killed_step_are_removed_by_the_next(host):
    host.executor().prepare();state=Path(host.paths.state);left=[state/'.images-x',state/'.checkout-x',state/'.register-x',state/'registry/checkouts/.install-x']
    for p in left:(p/'tree').mkdir(parents=True);(p/'tree/big').write_text('x');(p/'tree').chmod(0o555)
    host.executor().images(str(host.claude));host.executor().register();assert not any(p.exists() for p in left)
    (host.work/'kept/inside').mkdir(parents=True);(state/'.images-link').symlink_to(host.work/'kept')
    host.executor().images(str(host.claude));assert (host.work/'kept/inside').exists()


def test_a_checkout_this_machine_cannot_verify_in_time_is_refused(host):
    host.install();signed_in(host.executor());real=r._verify_checkout
    def slow(*a,**k):ei.time.sleep(.03);return real(*a,**k)
    assert ei.VERIFIED*.03>.25/2
    with patch.object(r,'_verify_checkout',slow),patch.object(ei,'LIMIT_S',.25):
        with pytest.raises(RuntimeRefused,match='executor_verification_too_slow'):host.executor().register()
        assert host.check()['installed']==('blocked','executor_verification_too_slow')


@pytest.mark.parametrize('bases',[{},{BASE:[]},{BASE:['python@sha256:'+'2'*64]}])
def test_nothing_is_built_unless_both_bases_are_already_here(host,bases):
    host.executor().prepare();host.engine.bases=bases
    with pytest.raises(RuntimeRefused,match='executor_base_image_missing'):host.executor().images(str(host.claude))
    assert not any(c[0]=='build' for c in host.engine.calls) and host.check()['base_images']==('blocked','executor_base_image_missing')


def test_images_set_the_search_path_and_import_everything_their_commands_need():
    for role,(folders,modules) in ei.IMPORTS.items():
        text=(ROOT/f'docker/agent-framework-pair/Dockerfile.{role}').read_text();path=re.search(r'^ENV (PATH=\S+)',text,re.M)[1]
        assert approved_environment((path,),role) and '0444' not in text and all(f+'/' in text for f in folders)
        build=(ROOT/f'docker/agent-framework-build/Dockerfile.{role}').read_text();assert re.search(r'^ENV (PATH=\S+)',build,re.M)[1]==path
    for name,module in (('relay/cli-entrypoint','entrypoint'),('relay/stdio-relay','relay'),('barrier/cli-gated-entrypoint','helper')):
        package=name.split('/')[0];text=(ROOT/('services/agent_executor_'+name)).read_text()
        assert f'from agent_executor_{package}.{module} import' in text and f'agent_executor_{package}.{module}' in ei.IMPORTS['cli'][1]


def test_lost_ownership_store_is_never_recreated(host):
    host.install();(Path(host.paths.state)/'ownership/ownership.sqlite').unlink()
    for run in (host.executor().prepare,lambda:host.executor().images(str(host.claude)),host.executor().register,host.executor().sign_in_command):
        with pytest.raises(RuntimeRefused,match='executor_ownership_missing'):run()


@pytest.mark.parametrize('change',[dict(commit=None),dict(principal='a b'),dict(extra='x'),dict(restore_epoch='x'),dict(schema='other'),dict(docker_api_version='latest')])
def test_unfilled_or_unknown_settings_are_refused_before_anything_exists(host,change):
    host.put('executor.json',dict(host.given,**change))
    with pytest.raises(ValueError):host.executor().prepare()
    assert not Path(host.paths.state).exists()


def test_example_settings_leave_out_exactly_what_this_host_must_say():
    given=json.loads((ROOT/'services/agent_executor_runtime/executor.example.json').read_text())
    assert {k for k,v in given.items() if v is None}=={'installation','restore_epoch','principal','worker_identity_ref','repository_id','commit','mirror','journal'}


@pytest.mark.parametrize('break_it,code',[
    (lambda e:setattr(e,'python','b'*64),'executor_image_content'),
    (lambda e:setattr(e,'enterable',False),'executor_image_import'),
    (lambda e:e.environment.append('GPG_KEY=x'),'executor_image_environment'),
    (lambda e:e.change.update(image={'User':'0:0'}),'executor_image_configuration'),
    (lambda e:e.change.update(image={'Volumes':{'/x':{}}}),'executor_image_configuration')])
def test_unexpected_image_is_never_recorded(host,break_it,code):
    host.executor().prepare();break_it(host.engine)
    with pytest.raises(RuntimeRefused,match=code):host.executor().images(str(host.claude))
    assert not (host.files/'images.json').exists()


def test_register_runs_only_with_the_interpreter_the_units_start(host):
    host.executor().prepare();host.executor().images(str(host.claude))
    with patch.object(ei.sys,'prefix','/usr'),pytest.raises(RuntimeRefused,match='executor_interpreter'):host.executor().register()
    assert not Path(host.paths.config).exists()


def test_a_policy_nobody_approved_is_not_registered(host):
    host.executor().prepare();host.executor().images(str(host.claude));raw,approved=policy()
    host.put('policy-authority.json',dict(approved,digest='0'*64))
    with pytest.raises(ValueError):host.executor().register()
    assert not Path(host.paths.config).exists() and host.check()['inputs'][0]=='blocked'


def test_state_others_can_read_or_another_sign_in_is_never_taken_over(host):
    host.executor().prepare();state=Path(host.paths.state)/'evidence';state.chmod(0o755)
    with pytest.raises(RuntimeRefused,match='executor_state'):host.executor().prepare()
    state.chmod(0o700);host.put('executor.json',dict(host.given,worker_identity_ref='other-sign-in'))
    with pytest.raises(RuntimeRefused,match='executor_identity_changed'):host.executor().prepare()


def test_a_kept_checkout_counts_only_for_its_own_commit(host):
    host.install();(kept,)=[p for p in (host.executor().root/'checkouts').iterdir() if not p.name.startswith('.')];end=r.time.monotonic()+5
    assert rc.kept_checkout(kept,host.commit,deadline=end)['archive_sha256']=='sha256:'+kept.name
    with pytest.raises(EngineUnavailable):rc.kept_checkout(kept,'0'*40,deadline=end)


def test_claude_binary_must_be_the_pinned_one(host):
    host.executor().prepare()
    with pytest.raises(ValueError,match='artifact digest mismatch'):host.executor().images(str(write(host.work/'other',b'other',0o500)))
    assert not any(c[0]=='build' for c in host.engine.calls)


@pytest.mark.parametrize('change,code',[
    (dict(network={'Internal':False}),'network'),(dict(network={'Options':{}}),'network'),(dict(network={'EnableIPv6':True}),'network'),
    (dict(proxy={'State':{'Running':False}}),'proxy'),(dict(proxy={'Config':{'Env':['EGRESS_ALLOW=api.anthropic.com,example.org']}}),'proxy'),
    (dict(proxy={'Config':{'Env':['A=b']}}),'proxy'),(dict(proxy={'Config':{'Cmd':['other']}}),'proxy'),(dict(proxy={'Mounts':[{'Source':'/x'}]}),'proxy'),
    *((dict(proxy={'HostConfig':h}),'proxy') for h in ({'PortBindings':{'3128/tcp':[{}]}},{'ReadonlyRootfs':False},{'CapDrop':None},{'CapAdd':['NET_ADMIN']},{'SecurityOpt':None})),
    (dict(proxy={'NetworkSettings':{'Networks':{ei.NETWORK:{'NetworkID':'8'*64}}}}),'proxy')])
def test_any_wider_way_out_is_refused(host,change,code):
    host.executor().prepare();host.executor().images(str(host.claude));host.engine.change=change
    for run in (host.executor().register,host.executor().sign_in_command):
        with pytest.raises(RuntimeRefused,match='executor_egress_'+code):run()
    assert not Path(host.paths.config).exists()


def test_compose_file_worker_and_installer_name_the_same_way_out():
    import yaml
    doc=yaml.safe_load((ROOT/'docker/agent-framework-egress/compose.yml').read_text());proxy=doc['services']['proxy'];net=doc['networks']['workers']
    assert proxy['entrypoint']==ei.PROXY_COMMAND and proxy['environment']==['EGRESS_ALLOW='+','.join(ei.EGRESS_HOSTS)] and 'ports' not in proxy
    assert net=={'name':ei.NETWORK,'internal':True,'driver_opts':{'com.docker.network.bridge.inhibit_ipv4':'true'}}
    assert entrypoint.ENV['HTTPS_PROXY']==f'http://{ei.PROXY}:3128' and proxy['container_name']==ei.PROXY


def test_enroll_needs_the_registered_profile_and_the_registered_way_out(host):
    from datetime import datetime,timezone
    out=host.install();signed_in(host.executor())
    evidence=lambda **k:str(write(host.work/'evidence.json',dict(dict(schema=ei.Executor.EVIDENCE,runtime_digest=out['runtime_digest'],observer='observer',
        observed_at=datetime.now(timezone.utc).isoformat(),passed=True),**k)))
    for change,code in ((dict(passed=False),'executor_evidence'),(dict(schema=ri.Reviewer.EVIDENCE),'executor_evidence'),(dict(runtime_digest='0'*64),'executor_evidence_other_runtime')):
        with pytest.raises(RuntimeRefused,match=code):host.executor().enroll('TK-x',evidence(**change))
    host.engine.network_id='8'*64                                                              # the network was made again
    with pytest.raises(RuntimeRefused,match='executor_register_again'):host.executor().enroll('TK-x',evidence())


def test_controller_start_puts_the_checkout_mount_back(host):
    host.install();config=load(host.paths.config);profile=Profile(**config.json('profile'));binds=Binds()
    rc.remount_profile(config.json('streams')['registry_directory'],profile.digest,binds=binds,deadline=r.time.monotonic()+5)
    assert binds.trees==host.binds.trees
    asked=[]
    class Stop(Exception):pass
    def remount(root,digest,**k):asked.append((str(root),digest));raise Stop
    physical=factory.Physical(None,None,None,profile,type('C',(),{'registry_root':'root'}))
    with patch.object(factory,'physical',lambda c:physical),patch.object(rc,'remount_profile',remount),pytest.raises(Stop):factory.compose_controller(config)
    assert asked==[('root',profile.digest)]


def test_units_run_the_installed_interpreter_and_the_slices_the_profile_names():
    text={p.name:p.read_text() for p in (Path(ei.__file__).parent/'units').iterdir()}
    for name,unit in text.items():
        if name.endswith('.service'):assert re.search('^ExecStart=/opt/minimoi/executor/venv/bin/python ',unit,re.M),name
        if 'review' not in name:
            for named in re.findall(r'minimoi-[a-z-]+\.(?:service|slice)',unit):assert named in text and 'review' not in named
    assert re.search('stream-supervisor$',text['minimoi-executor-streams.service'],re.M)
    for name in ei.Executor.CGROUPS.values():assert name in text and parent_relative(name) and name in text['minimoi-executor-watchdog.service']


# -- the read-only check
def test_check_reports_every_problem_and_changes_nothing(host):
    shutil.rmtree(host.etc);before=sorted(host.work.rglob('*'));found=host.check()
    assert set(found)==set(readiness.Check.PROBES) and sorted(p for p in host.work.rglob('*') if p.name!='meminfo')==before
    assert {k for k,(state,_) in found.items() if state=='ok'}=={'python','code_trees','memory','disk','slices'}-({'disk'} if found['disk'][0]!='ok' else set())
    assert found['settings'][1].startswith('not found: ') and found['installed']==('next','run prepare')


def test_check_follows_the_steps(host):
    steps=[('run prepare',lambda:host.executor().prepare()),('run images',lambda:host.executor().images(str(host.claude))),
           ('the owner signs in (sign-in)',lambda:signed_in(host.executor())),('run register',lambda:host.executor().register())]
    for expected,do in steps:assert host.check()['installed']==('next',expected);do()
    found=host.check();assert found['installed'][0]=='ok' and re.fullmatch(r'registered; one verification takes \d+ ms',found['installed'][1]),found['installed']
    assert all(found[k][0]=='ok' for k in ('settings','inputs','base_images','repository','journal','egress','engine')) and found['database']==('blocked','OperationalError')
    before=snapshot(host);host.check();assert snapshot(host)==before
    host.engine.running=False;assert host.check()['egress'][0]=='next'


def test_check_names_the_folder_another_user_could_replace(host):
    (host.work/'canonical').chmod(0o775);state,detail=host.check()['journal'];assert state=='blocked' and detail==f"{host.work/'canonical'} can be changed by its group or others"
    (host.work/'link').symlink_to(host.work/'canonical');assert readiness.untrusted(str(host.work/'link')).endswith('is a symbolic link')


def test_check_measures_memory_disk_engine_and_code(host):
    low=write(host.work/'low',b'MemAvailable: 1010688 kB\nSwapTotal: 2096128 kB\nSwapFree: 375808 kB\n')   # staging on 7 December
    state,detail=host.check(meminfo=str(low))['memory'];assert state=='blocked' and detail.startswith('987 MiB available, 1680 MiB already swapped')
    with patch.object(readiness.shutil,'disk_usage',lambda p:type('U',(),{'free':100*readiness.MIB})):assert host.check()['disk'][0]=='blocked'
    with patch.object(host.engine,'info',lambda *a:b'cgroupfs 2',create=True):assert host.check()['engine']==('blocked','docker_cgroup_systemd_v2_required')
    host.put('executor.json',dict(host.given,docker_api_version='1.45'));assert host.check()['engine']==('blocked','docker offers 1.24 to 1.44, executor.json names 1.45')
    other=host.work/'other-tree'
    for name in ei.TREES:(other/name).mkdir(parents=True);(other/name/'x.py').write_text('x')
    for p in (other,*other.iterdir()):p.chmod(0o755)
    assert readiness.Check(ei.Paths(**dict(vars(host.paths),custodian=str(other)))).report()[1]['detail']=='custodian_code_differs'


def test_check_never_prints_what_a_file_holds(host):
    host.put('task-bindings.json',b'{"secret-value"');host.put('database.dsn',b'host=/nonexistent password=secret-value')
    assert 'secret-value' not in json.dumps(host.check())


ENTRY="""
import importlib,sys
from pathlib import Path
root=sys.argv[1];sys.path.insert(0,root)
for name in ('__main__','executor_install','reviewer_install','readiness','admissions','factory'):importlib.import_module('services.agent_executor_runtime.'+name)
from services.agent_executor_streams import __main__
from core.mc_delegation_runner import cli,dispatcher_adapter
from core.mc_delegation_dispatcher import cards,scoped_execution,store
from core.minimoi_actions import binding_store,qualification
from services.agent_coordinator import executor_admission,installed_admission
from services.partnership_tasks import contracts,harness_port,root_admission,service
cards.Catalogue.load();assert any(Path(contracts._DEFAULT_DIR).iterdir())
import psycopg2.extras
from core.mc_tools import policy
files=[(k.split('.')[0],getattr(m,'__file__',None) or '') for k,m in sys.modules.items()]
print(*sorted({k for k,f in files if 'site-packages' in f}))
"""


def test_every_entry_point_starts_from_exactly_the_folders_the_guide_names():
    """Run from the repository, a folder or package missing from the host's copy would never show."""
    work=trusted_directory()
    try:
        tracked=subprocess.run(['git','-C',str(ROOT),'ls-files','-zco','--exclude-standard','--',*(t+'/*.py' for t in ei.TREES),
            *(t+'/*.json' for t in ei.TREES)],capture_output=True,check=True).stdout.decode().split('\0')
        for name in filter(None,tracked):
            if (ROOT/name).is_file():(work/name).parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(ROOT/name,work/name)
        out=subprocess.run([sys.executable,'-I','-c',ENTRY,str(work)],cwd=work,capture_output=True,text=True,timeout=60)
        assert out.returncode==0,out.stderr[-600:]
        assert set(out.stdout.split())<={'psycopg2','jsonschema','jsonschema_specifications','referencing','rpds','attr','attrs','typing_extensions',
                                         'idna','_distutils_hack'} # idna: an optional format check of jsonschema
    finally:shutil.rmtree(work)
