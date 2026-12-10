"""Installer only: the research executor, the first installation on a host.

Its values come from executor.json, pins.json and five private files the
operator puts beside it. Steps, in order, each run by root (EXECUTOR_SETUP.md):

  check     what is missing or too small on this host; changes nothing
  prepare   state directories, registry, ownership store, an empty worker home
  images    build both worker images from pinned local parts, without a network
  sign-in   interactive provider sign-in into that home, by the owner
  register  readonly checkout, profile with its retained closure, configuration
  enroll    one task: card, session, binding, qualification, credential

All but enroll can be repeated, also after a stop at any point. enroll is per
task and lasts under an hour; it needs an independent observer's evidence for
exactly this runtime and never produces that evidence itself. Nothing here starts
a service, changes the database schema, pulls an image or opens a network. No
provider credential is read, copied or printed.
"""
from dataclasses import asdict,dataclass
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from uuid import UUID

from core.mc_delegation_runner import container_backend as contracts,host as host_module
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.config import approved_environment
from services.agent_executor_linux.review_checkout import ReadOnlyBind,_installing,kept_checkout
from services.agent_executor_operator.profile import Profile
from services.agent_executor_streams.__main__ import CONFIG as STREAMS
from .configuration import CONFIG,OPERATION,SCHEMA,TRANSPORT,decode,directory,load,need,private_bytes
from .factory import validate
from .closure import RuntimeClosure
from .seat_install import SOCKET,Seat,encoded,entry,label,put,step,sweep

NETWORK='minimoi-exec-egress';PROXY='minimoi-exec-egress-proxy'
EGRESS_HOSTS=('api.anthropic.com','claude.ai','platform.claude.com','console.anthropic.com')
PROXY_COMMAND=['tini','-g','--','node','/opt/minimoi/mc-agent/egress-proxy.mjs']
# The engine verifies a launch this often within its shortest limit (adapter.close_input, rpc.Client).
VERIFIED,LIMIT_S=7,.25
# Copies of what the board itself uses, put here by the operator.
INPUTS={'authority':'authority.json','policy':'policy.json','policy_authority':'policy-authority.json','task_bindings':'task-bindings.json'}
DSN='database.dsn'
# What the runtime imports and reads on the host; the images also come from `docker`.
TREES=('core','services','domains','utils','contracts')
# The host half of what runs; the image half is whatever the assembler copied.
HOST_CODE=tuple('services/agent_executor_'+n for n in ('barrier','linux','operator','relay','runtime','streams'))
INSPECT=('run','--rm','--pull=never','--network=none','--read-only','--cap-drop=ALL','--security-opt=no-new-privileges:true','--memory=128m')
# What each image's fixed commands import, and from where.
IMPORTS={'cli':(['/opt/minimoi-relay','/opt/minimoi-barrier'],('agent_executor_relay.entrypoint','agent_executor_relay.relay','agent_executor_barrier.helper')),
         'tools':(['/app','/opt/minimoi-barrier'],('services.agent_executor_tools.__main__','agent_executor_barrier.helper'))}
GIT={'PATH':'/usr/bin:/bin','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_TERMINAL_PROMPT':'0','GIT_NO_REPLACE_OBJECTS':'1'}


@dataclass(frozen=True)
class Paths:
    config:str=CONFIG
    streams:str=STREAMS
    files:str='/etc/minimoi/executor'
    state:str='/var/lib/minimoi/executor'
    bundle:str='/opt/minimoi/executor'
    prefix:str='/opt/minimoi/executor/venv'
    custodian:str='/opt/minimoi-host'
    socket:str=SOCKET


def docker(*args,timeout=30):
    """This host's own engine, whatever the caller's environment or context says."""
    return subprocess.run(['/usr/bin/docker','--host','unix://'+SOCKET,*args],env={'PATH':'/usr/bin:/bin','HOME':'/root','DOCKER_BUILDKIT':'1'},
        stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=timeout).stdout


class Executor(Seat):
    NAME,TITLE,PROFILE,PROPOSAL='executor','Research executor',contracts.PROFILE,'research'
    EVIDENCE='executor-qualification-evidence/1'
    CGROUPS={'cli':'minimoi-exec-cli.slice','tools':'minimoi-exec-tools.slice'}

    def __init__(self,paths=Paths(),kernel=None,*,docker=docker,binds=None,mounts=None):
        super().__init__(paths,kernel)
        self.docker,self.binds,self.mounts=docker,binds or ReadOnlyBind(),mounts or r.ReadOnlyCheckoutMount()
        g=self.given=decode(private_bytes(str(self.files/'executor.json')))
        names={'principal','data_scope','host_id','operator_id','seat','worker_ref','worker_identity_ref','repository_id'}
        need(type(g) is dict and set(g)==names|{'schema','installation','restore_epoch','commit','mirror','journal','docker_api_version'}
             and g['schema']=='research-executor/1','executor_input')
        need(all(label(g[k]) for k in names) and all(type(g[k]) is str and g[k] for k in g),'executor_input')
        need(str(UUID(g['restore_epoch']))==g['restore_epoch'] and re.fullmatch(r'1\.[0-9]{2}',g['docker_api_version']),'executor_input')
        self.root=self.state/'registry'

    @property
    def shared(self):return load(str(self.files/'runtime.json'))

    def prepare(self):
        parent=self.state.parent
        if not parent.exists():parent.mkdir(mode=0o700)
        os.close(directory(str(parent)))
        return self._seat('registry')

    def _host(self,values):
        g=self.given;pin=dict(path=sys.executable,version='%d.%d'%sys.version_info[:2],prefix=sys.prefix,packages=host_module.packages_digest())
        return {'schema':host_module.SCHEMA,'host_id':g['host_id'],'environment':'dev','principal':g['principal'],'roles':['worker'],
            'expected_availability':'always_on','unreachable_grace_s':900,'service_manager':'systemd',
            'authority':{'endpoint_id':'dev-authority','dsn_file':str(self.files/DSN),'values':str(values)},
            'capabilities':[f"repo:{g['repository_id']}",'scope:research','actor:claude-code'],'concurrency':1,
            'artifact_root':str(self.state/'artifacts'),'workspace_root':str(self.state/'workspace'),
            'mirrors':{g['repository_id']:g['mirror']},'interpreter':pin,'bundle_root':self.paths.bundle,'clock_check':'on'}

    # -- images
    def images(self,claude):
        with self._stopped():return self._images(claude)

    def bases(self):
        """(assembler, pins file), once both base images are here under their pinned names: a build would fetch a missing one."""
        spec=importlib.util.spec_from_file_location('executor_image_assembler',Path(self.paths.bundle)/'docker/agent-framework-pair/assemble.py')
        assembler=importlib.util.module_from_spec(spec);spec.loader.exec_module(assembler)
        path=self.files/'pins.json';private_bytes(str(path));pins=assembler.pins(path)
        for pin in (pins['cli_base'],pins['tools_base']):
            try:found=json.loads(self.docker('image','inspect',pin))[0]
            except subprocess.CalledProcessError:need(False,'executor_base_image_missing')
            need(pin in (found.get('RepoDigests') or []),'executor_base_image_missing')
        return assembler,path

    def _images(self,claude):
        bundle=Path(self.paths.bundle);templates=bundle/'docker/agent-framework-pair';assembler,pins=self.bases()
        work=Path(tempfile.mkdtemp(prefix='.images-',dir=self.state))
        try:
            context=work/'context';manifest=assembler.assemble(bundle,templates,pins,Path(claude),context);pinned=manifest['pins']
            sources={'image/'+n:(context/n).read_bytes() for n in manifest['files'] if n!='cli/retained/claude'}
            sources['image/SOURCE_MANIFEST.json']=r.canonical(manifest)
            # Everything else the host imports, as one digest for each tree: the independent check compares them.
            sources['host-trees.json']=r.canonical({n:host_module.tree_digest(bundle/n)[0] for n in TREES})
            for folder in HOST_CODE:
                for path in sorted((bundle/folder).rglob('*')):
                    if path.is_file() and (path.suffix=='.py' or '.' not in path.name) and 'evidence' not in path.parts:
                        sources['host/'+str(path.relative_to(bundle))]=path.read_bytes()
            relay={n:d for n,d in sources.items() if n.startswith(('image/cli/relay/','image/cli/bin/'))}
            end=time.monotonic()+120
            def kept(files):
                # One file: every verification of a launch reads all of it again, within a quarter of a second.
                raw=r.canonical({n:d.decode() for n,d in files.items()});return self._closure({'files':{'sources.json':r.sha(raw)}},{'sources.json':raw},'source',end)
            code,relay=kept(sources),kept(relay)
            images,environments={},{}
            for role in ('cli','tools'):
                # Tagged: an untagged image is what a cleanup removes first.
                self.docker('build','--pull=false','--network=none','--iidfile',str(work/role),'--tag',f'minimoi-exec-{role}:{code[7:19]}',
                            str(context/role),timeout=900)
                images[role]=(work/role).read_text().strip();environments[role]=self._image(role,images[role])
            for role,found in (('cli',{'/usr/local/bin/python3':pinned['cli_python_sha256'],'/opt/claude/claude':pinned['claude_sha256']}),
                               ('tools',{'/usr/local/bin/python3':pinned['tools_python_sha256']})):
                out=self.docker(*INSPECT,'--entrypoint','/usr/bin/sha256sum',images[role],*found,timeout=60).decode()
                need([line.split()[0] for line in out.splitlines()]==list(found.values()),'executor_image_content')
            for role,(folders,modules) in IMPORTS.items():
                # As the worker's own user: a folder it cannot enter would only show at the first launch.
                try:self.docker(*INSPECT,'--entrypoint','/usr/local/bin/python3',images[role],'-I','-c',
                                f'import sys;sys.path[:0]={folders!r};import '+','.join(modules),timeout=60)
                except subprocess.CalledProcessError:need(False,'executor_image_import')
        finally:shutil.rmtree(work)
        put(self.files/'images.json',encoded(dict(schema='executor-images/1',images=images,environments=environments,code_manifest=code,relay_manifest=relay)))
        return {'images':images,'code_digest':code}

    def _image(self,role,identity):
        """The image as the engine will check it again before every create. Returns its environment."""
        doc=json.loads(self.docker('image','inspect',identity))[0];c=doc['Config'];uid=65531 if role=='cli' else 65532
        need(doc['Id']==identity and c['User']==f'{uid}:{uid}' and c['Entrypoint']==[f'/opt/executor-tools/{role}-gated-entrypoint']
             and not c.get('Cmd') and c['WorkingDir']=='/work' and not any(c.get(k) for k in ('Volumes','ExposedPorts','OnBuild'))
             and c.get('Healthcheck') in (None,{},{'Test':['NONE']}),'executor_image_configuration')
        environment=list(c.get('Env') or [])
        try:approved_environment(tuple(environment),role)
        except Exception:need(False,'executor_image_environment')
        return environment

    def _built(self):
        path=self.files/'images.json';need(path.exists(),'executor_images_missing');built=decode(private_bytes(str(path)))
        for role in ('cli','tools'):need(self._image(role,built['images'][role])==built['environments'][role],'executor_image_configuration')
        return built

    def egress(self):
        """(network id, digest) of the one restricted way out, as it is now."""
        net=json.loads(self.docker('network','inspect',NETWORK))[0];proxy=json.loads(self.docker('container','inspect',PROXY))[0]
        c,h=proxy['Config'],proxy['HostConfig'];env=dict(e.split('=',1) for e in c['Env'])
        need(net['Internal'] is True and net['Driver']=='bridge' and not net.get('EnableIPv6')
             and (net.get('Options') or {}).get('com.docker.network.bridge.inhibit_ipv4')=='true','executor_egress_network')
        need(proxy['State']['Running'] is True and NETWORK in proxy['NetworkSettings']['Networks']
             and proxy['NetworkSettings']['Networks'][NETWORK]['NetworkID']==net['Id'],'executor_egress_proxy')
        need([*(c['Entrypoint'] or []),*(c['Cmd'] or [])]==PROXY_COMMAND and env.get('EGRESS_ALLOW')==','.join(EGRESS_HOSTS)
             and 'EGRESS_PORT' not in env and not h['Privileged'] and not h.get('PortBindings') and not proxy.get('Mounts'),'executor_egress_proxy')
        need(h.get('ReadonlyRootfs') is True and h.get('CapDrop')==['ALL'] and not h.get('CapAdd')
             and h.get('SecurityOpt') in (['no-new-privileges:true'],['no-new-privileges']),'executor_egress_proxy')
        return net['Id'],r.sha(r.canonical(dict(schema='executor-egress/1',network=NETWORK,hosts=EGRESS_HOSTS,proxy_image=proxy['Image'],command=PROXY_COMMAND)))

    def sign_in_command(self,docker='/usr/bin/docker'):
        return self._sign_in(self._built()['images']['cli'],self.egress()[0],docker)

    # -- configuration
    def inputs(self):
        """The operator's copies, each read as the runtime will read it."""
        from core.mc_delegation_dispatcher.store import Authority
        from core.mc_tools.policy import compile_policy
        from services.partnership_tasks.auth import Bindings
        raw={k:private_bytes(str(self.files/n)) for k,n in INPUTS.items()}
        need(private_bytes(str(self.files/DSN),limit=16384).strip(),'executor_database_file')
        authority=Authority.parse(decode(raw['authority']))
        need(authority.environment=='dev' and authority.speaks_v2 and authority.hosts is not None and authority.sweeper is not None,'executor_authority_values')
        compile_policy(raw['policy'],raw['policy_authority']);Bindings(decode(raw['task_bindings']))
        return raw

    def journal(self):
        path=self.given['journal'];fd=directory(path)
        try:st=os.fstat(fd)
        finally:os.close(fd)
        os.close(directory(path+'/journal'));return {'path':path,'device':st.st_dev,'inode':st.st_ino}

    def _checkout(self,deadline):
        """The commit's files behind a host readonly mount, installing what is missing."""
        g=self.given;os.close(directory(g['mirror']))
        with _installing(self.root,deadline):
            sweep(self.root/'checkouts','.install-')
            links=tuple(sorted(p for p,f in r.git_tree(g['mirror'],g['commit'],deadline=deadline).items() if f['symlink']))
            work=Path(tempfile.mkdtemp(prefix='.checkout-',dir=self.state));archive=work/'source.tar'
            try:
                with open(archive,'xb') as out:
                    subprocess.run(['/usr/bin/git','-C',g['mirror'],'archive','--format=tar',g['commit']],env=GIT,stdin=subprocess.DEVNULL,
                        stdout=out,stderr=subprocess.DEVNULL,check=True,timeout=max(.1,deadline-time.monotonic()))
                archive.chmod(0o600)
                with open(archive,'rb') as stream:kept=self.root/'checkouts'/hashlib.file_digest(stream,'sha256').hexdigest()
                checkout=kept_checkout(kept,g['commit'],deadline=deadline) if kept.exists() else \
                    r.install_checkout(self.root,g['mirror'],g['commit'],archive,deadline=deadline,omit_symlinks=links)
            finally:shutil.rmtree(work)
            self.binds.ensure(kept/'tree',deadline=deadline)
            return r.seal_checkout(self.root,checkout,mounts=self.mounts,deadline=deadline)

    def pace(self,profile):
        """Every launch verifies its sources and its whole checkout again, several times per call to the
        engine. Too many files for this machine, and a finished run could not hand in its result."""
        end=time.monotonic()+30;checkout=r._profile(self.root,profile.digest,end)['checkout'];took=[]
        for _ in range(5):
            began=time.monotonic();RuntimeClosure(str(self.root),profile,self.given['host_id'],self.given['operator_id']).verify()
            r._verify_checkout(self.root,checkout,profile.commit,end,mounts=self.mounts);took.append(time.monotonic()-began)
        need(min(took)*VERIFIED<=LIMIT_S/2,'executor_verification_too_slow');return min(took)

    def _kept(self,name):return self.shared.contents[name]

    def follows(self):
        """The live configuration is what was registered last, or an enrollment made from it."""
        base=self.shared
        try:live=load(self.paths.config)
        except (OSError,ValueError):return False
        rest=lambda c:{k:v for k,v in c.document.items() if k!='files'}
        return rest(live)==rest(base) and all(live.contents[k]==v for k,v in base.contents.items() if k not in ('host','executor_mappings'))

    def register(self):
        with self._stopped():return self._register()

    def _register(self):
        end=time.monotonic()+600;g=self.given;need(Path(sys.prefix)==Path(self.paths.prefix),'executor_interpreter')
        raw,journal,built=self.inputs(),self.journal(),self._built();network,egress=self.egress();checkout=self._checkout(end)
        profile=self._profile_closure(Profile(g['principal'],g['repository_id'],g['commit'],built['images']['cli'],built['images']['tools'],
                built['code_manifest'],'sha256:'+'0'*64,egress,'research-checkout',g['worker_ref'],'research-relay'),
            checkout=checkout,projection=checkout['projection_sha256'],relay=built['relay_manifest'],
            image_environments=built['environments'],network_id=network,deadline=end)
        self.pace(profile);requirement=self._requirement(profile)
        streams=dict({k+'_directory':str(self.state/v) for k,v in (('ownership','ownership'),('evidence','evidence'),('state','streams'),('registry','registry'))},
                     docker_socket=self.paths.socket,docker_api_version=g['docker_api_version'])
        # Each registration has its own copies, in a folder named by their content. Whatever
        # stops this step, the configuration in use keeps the files it was made with.
        self._hosts();files=dict(raw,host_inventory=private_bytes(str(self.files/'hosts.json')),streams=encoded(streams),
            profile=encoded(asdict(profile)),executor_mappings=encoded([]),qualifications=encoded([asdict(requirement)]),host=encoded(self._host('authority.json')))
        folder=self.files/'registered'/r.sha(r.canonical({k:r.sha(v) for k,v in files.items()}))[7:]
        host=self._host(folder/'authority.json');host_module.parse(host);files['host']=encoded(host)
        for path in (folder.parent,folder):
            if not path.exists():path.mkdir(mode=0o700)
        for name,data in files.items():put(folder/(name+'.json'),data)
        document=dict({k:g[k] for k in ('installation','restore_epoch','principal','data_scope','host_id','operator_id')},schema=SCHEMA,
            environment='dev',database_dsn_file=str(self.files/DSN),journal=journal,operation=OPERATION,transport_ref=TRANSPORT,
            output_limit_bytes=262144,clock_bound_s=.25,
            files={k:{'path':str(folder/(k+'.json')),'sha256':hashlib.sha256(data).hexdigest()} for k,data in files.items()})
        base,draft=self.files/'runtime.json',self.files/'.runtime-draft.json';document=encoded(document)
        put(draft,document)
        try:validate(load(str(draft)))
        finally:draft.unlink()
        put(self.paths.streams,files['streams'])  # what the stream custodian starts from
        if not (base.exists() and private_bytes(str(base))==document and self.follows()):
            # An enrollment of the earlier registration ends here. The base comes last, so a stop in between is repeated.
            put(self.paths.config,document);put(base,document)
        return {'profile_digest':profile.digest,'runtime_digest':requirement.runtime_digest,'enrolled':bool(load(self.paths.config).json('executor_mappings'))}

    def _current(self,profile):
        """The way out is still the registered one."""
        network,egress=self.egress();return (r._profile(self.root,profile.digest,time.monotonic()+5)['network_id'],profile.egress_digest)==(network,egress)

    def _accept(self,config):validate(config)


def main(argv):
    if argv==['check']:
        from .readiness import main as check
        return check()
    return step(argv,Executor,{'prepare':0,'images':1,'sign-in':0,'register':0,'enroll':2})


if __name__=='__main__':entry(main)
