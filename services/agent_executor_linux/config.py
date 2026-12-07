"""Fixed Engine create/config verification. Inputs come only from trusted registry.

References are resolved from the retained host registry. Independent execution
qualification remains an operator requirement; these structures do not grant it
or authenticate task arguments.
Docker API v1.45 is the source contract; actual installed Engine qualification is
still required. No API call, image pull, credential read or filesystem mutation.
"""
from dataclasses import dataclass
import copy
import json
import os
import re

from services.agent_executor_operator.engine import TOOLS_ARGV, TOOLS_PYTHON_ENV
from services.agent_executor_operator.profile import TOOLS_PROFILES
from .docker_api import EngineUnavailable

DIGEST = re.compile(r'sha256:[0-9a-f]{64}')
CID = re.compile(r'[0-9a-f]{64}')
NAME = re.compile(r'minimoi-exec-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})-(cli|tools)')
COMMON = {'name','role','labels','image','uid','readonly_root','privileged','cap_drop',
          'no_new_privileges','restart','pid_mode','ipc','pids_limit','memory_bytes',
          'memory_swap_bytes','nano_cpus','docker_socket','host_home','relay_ref',
          'code_digest','config_digest','network','checkout_ref','auth_ref','command_profile'}
LABELS = {'operator','launch','intent','profile','principal','environment','repository','commit','role'}


def need(ok):
    if not ok:
        raise EngineUnavailable('engine_effective_configuration_refused')


def plan_copy(plan):
    need(type(plan) is dict and plan.get('role') in ('cli','tools'))
    role=plan['role'];extra={'checkout_readonly'} if role=='tools' else {'egress_digest'}
    need(set(plan)==COMMON|extra)
    name=NAME.fullmatch(plan['name']) if type(plan['name']) is str else None
    need(name is not None and name[2]==role)
    labels=plan['labels'];need(type(labels) is dict and set(labels)==LABELS)
    need(all(type(x) is str and 0<len(x)<=256 for x in labels.values()))
    need(labels['launch']==name[1] and labels['role']==role and labels['environment']=='dev')
    need(all(DIGEST.fullmatch(plan[k] or '') for k in ('image','code_digest','config_digest')))
    need(all(DIGEST.fullmatch(labels[k]) for k in ('intent','profile')))
    need(re.fullmatch(r'(?:[0-9a-f]{40}|[0-9a-f]{64})',labels['commit']) is not None)
    allowed=set(TOOLS_PROFILES.values()) if role=='tools' else set(TOOLS_PROFILES)
    command=plan.get('command_profile');need(type(command) is str and command in allowed)
    build=is_build(plan)
    memory=2147483648 if build and role=='tools' else 536870912
    fixed={'uid':65532 if role=='tools' else 65531,'readonly_root':True,'privileged':False,
           'cap_drop':['ALL'],'no_new_privileges':True,'restart':'no','pid_mode':'private',
           'ipc':'none','pids_limit':32,'memory_bytes':memory,'memory_swap_bytes':memory,
           'nano_cpus':1000000000,'docker_socket':False,'host_home':False,
           'network':'none' if role=='tools' else 'qualified-subscription-egress',
           'command_profile':command}
    need(all(type(plan[k]) is type(v) and plan[k]==v for k,v in fixed.items()))
    refs=('relay_ref','checkout_ref') if role=='tools' else ('relay_ref','auth_ref')
    need(all(type(plan[k]) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',plan[k]) for k in refs))
    need(plan['auth_ref'] is None if role=='tools' else plan['checkout_ref'] is None)
    if role=='tools':need(plan['checkout_readonly'] is True)
    else:need(type(plan['egress_digest']) is str and DIGEST.fullmatch(plan['egress_digest']))
    return copy.deepcopy(plan)


def absolute(path):
    need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path
         and path!='/' and '\x00' not in path and '\n' not in path)
    return path


@dataclass(frozen=True)
class ResolvedLaunch:
    """Already-verified registry result, not a deserializable request envelope.

    Registry MUST verify exact retained code/config/profile/build references
    and no-symlink paths. Egress/image execution qualification is separately
    required by the operator. Auth home is a dedicated worker-only
    mutable directory; no owner/home inheritance. Each role gets its own retained
    systemd slice, and one original container per slice allocation.
    """
    plan_json: str
    cgroup_parent: str
    checkout: str|None = None
    auth_home: str|None = None
    relay_directory: str|None = None
    brief_file: str|None = None
    network_id: str|None = None
    image_environment: tuple[str,...] = ()
    gate_directory: str|None = None
    gate_directory_identity: tuple[int,...] = ()
    gate_ready_identity: tuple[int,...] = ()
    gate_release_identity: tuple[int,...] = ()
    build: object = None

    @property
    def plan(self):
        return plan_copy(json.loads(self.plan_json))

    def checked(self):
        plan=self.plan
        build=is_build(plan)
        if build:
            from services.agent_executor_build.preparation import BuildPaths
            need(type(self.build) is BuildPaths)
            try:self.build.checked()
            except ValueError:need(False)
        else:need(self.build is None)
        approved_environment(self.image_environment,plan['role'])
        absolute(self.gate_directory)
        gate_identity(self.gate_directory_identity,5,0,0o755)
        gate_identity(self.gate_ready_identity,6,plan['uid'],0o620)
        gate_identity(self.gate_release_identity,6,plan['uid'],0o640)
        need(type(self.cgroup_parent) is str and re.fullmatch(r'minimoi-exec-[a-z0-9-]+\.slice',self.cgroup_parent))
        if plan['role']=='tools':
            absolute(self.checkout)
            need(all(x is None for x in (self.auth_home,self.relay_directory,self.brief_file,self.network_id)))
        else:
            need(self.checkout is None and type(self.network_id) is str and CID.fullmatch(self.network_id))
            paths=[absolute(x) for x in (self.auth_home,self.relay_directory,self.brief_file)]
            need(len(set(paths))==3)
            need(not any(a.startswith(b+'/') for a in paths for b in paths if a!=b))
        sources=[p for p in (self.checkout,self.auth_home,self.relay_directory,self.brief_file) if p is not None]
        if build:
            sources+=[self.build.workspace,self.build.control,self.build.base_tree,self.build.config_directory,
                      self.build.gate_directory,self.build.base_snapshot]
        need(all(self.gate_directory!=p and not self.gate_directory.startswith(p+'/')
                 and not p.startswith(self.gate_directory+'/') for p in sources))
        return plan


def is_build(plan):
    return plan['command_profile'] in ('build-tools-v1','claude-subscription-build-v1')


def gate_identity(value,length,gid,mode):
    need(type(value) is tuple and len(value)==length and all(type(n) is int and n>=0 for n in value))
    need(value[1]>0 and value[2:5]==(0,gid,mode))
    if length==6:need(value[5]==1)
    return value


def approved_environment(entries,role):
    need(type(entries) is tuple and len(entries)<=8)
    fixed={'PATH':'/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
           'LANG':'C.UTF-8','LC_ALL':'C.UTF-8','HOME':'/tmp' if role=='tools' else '/work',
           'PYTHONDONTWRITEBYTECODE':'1','PYTHONSAFEPATH':'1'}
    if role=='tools':fixed['PYTHONPATH']='/app'
    out={}
    for entry in entries:
        need(type(entry) is str and '=' in entry and len(entry)<=256)
        key,value=entry.split('=',1);need(key not in out)
        if key=='PYTHON_VERSION':need(re.fullmatch(r'3\.(?:12|13|14)\.[0-9]{1,2}',value))
        elif key=='PYTHON_SHA256':need(CID.fullmatch(value))
        else:need(key in fixed and value==fixed[key])
        out[key]=value
    return out


def create_body(resolved):
    need(type(resolved) is ResolvedLaunch)
    p=resolved.checked();tools=p['role']=='tools';build=is_build(p)
    mounts=[]
    def mount(source,target,readonly):
        mounts.append({'Type':'bind','Source':source,'Target':target,'ReadOnly':readonly,
                       'BindOptions':{'Propagation':'rprivate'}})
    if tools and build:
        # Build tools see only their own launch workspace, the readiness spool,
        # the readonly retained base tree and fixed configuration. No checkout.
        paths=resolved.build
        mount(paths.workspace,'/workspace',False)
        mount(paths.control,'/run/build',False)
        mount(paths.base_tree,'/run/build-base',True)
        mount(paths.config_directory,'/run/build-config',True)
    elif tools:
        mount(resolved.checkout,'/checkout',True)
    else:
        mount(resolved.auth_home,'/work',False)
        mount(resolved.relay_directory,'/run/research',True)
        mount(resolved.brief_file,'/run/research/brief.txt',True)
        if build:mount(resolved.build.gate_directory,'/run/build-start',True)
    mount(resolved.gate_directory,'/run/executor-start',True)
    entry=('/opt/executor-tools/'+('build-' if build else '')+('tools' if tools else 'cli')+'-gated-entrypoint')
    env=approved_environment(resolved.image_environment,p['role'])
    env.update(dict(TOOLS_PYTHON_ENV) if tools else {'HOME':'/work','LANG':'C.UTF-8','LC_ALL':'C.UTF-8','PYTHONSAFEPATH':'1','PYTHONDONTWRITEBYTECODE':'1'})
    return {'Image':p['image'],'Hostname':p['name'],'Domainname':'','User':f"{p['uid']}:{p['uid']}",
        'AttachStdin':tools,'AttachStdout':True,'AttachStderr':True,'Tty':False,
        'OpenStdin':tools,'StdinOnce':tools,'Env':[f'{k}={v}' for k,v in sorted(env.items())],
        'Entrypoint':[entry],
        'Cmd':[],
        'WorkingDir':'/work','Labels':p['labels'],
        'Healthcheck':{'Test':['NONE']},'StopSignal':'SIGKILL','NetworkDisabled':tools,
        'HostConfig':{'ReadonlyRootfs':True,'Privileged':False,'CapDrop':['ALL'],'CapAdd':[],
            'SecurityOpt':['no-new-privileges:true'],'RestartPolicy':{'Name':'no','MaximumRetryCount':0},
            'PidMode':'','IpcMode':'none','CgroupnsMode':'private','CgroupParent':resolved.cgroup_parent,
            'UsernsMode':'','PidsLimit':32,'Memory':p['memory_bytes'],'MemorySwap':p['memory_swap_bytes'],
            'NanoCpus':1000000000,'OomKillDisable':False,'Init':False,'AutoRemove':False,
            'NetworkMode':'none' if tools else resolved.network_id,'PublishAllPorts':False,
            'PortBindings':{},'Devices':[],'DeviceRequests':[],'GroupAdd':[],
            'Cgroup':'','UTSMode':'','OomScoreAdj':0,
            'MaskedPaths':['/proc/acpi','/proc/asound','/proc/interrupts','/proc/kcore',
                '/proc/keys','/proc/latency_stats','/proc/timer_list','/proc/timer_stats',
                '/proc/sched_debug','/proc/scsi','/sys/firmware','/sys/devices/virtual/powercap'],
            'ReadonlyPaths':['/proc/bus','/proc/fs','/proc/irq','/proc/sys','/proc/sysrq-trigger','/sys'],
            'Binds':[],'VolumesFrom':[],'Links':[],'ExtraHosts':[],'Dns':[],'DnsSearch':[],
            'DnsOptions':[],'Sysctls':{},'Mounts':mounts,
            'Tmpfs':{'/tmp':'rw,noexec,nosuid,nodev,size=16777216,mode=1777'},
            'LogConfig':{'Type':'none','Config':{}}}}


def verify_image(image, resolved):
    p=resolved.checked();need(type(image) is dict and image.get('Id')==p['image'])
    c=image.get('Config');need(type(c) is dict)
    # Env/volumes can be merged by Docker even when create supplies overrides.
    # Image import closure is independently checked by registry before this call.
    need(sorted(c.get('Env') or [])==sorted(resolved.image_environment))
    need(not c.get('Volumes') and not c.get('OnBuild'))
    need(c.get('Healthcheck') in (None,{}, {'Test':['NONE']}))
    need(not c.get('ExposedPorts'))
    expected=create_body(resolved)
    for key in ('Entrypoint','Cmd','WorkingDir','User'):
        need(key in c and _same(c[key],expected[key]))


def _same(actual,expected):
    # Docker normalizes empty collection fields to null. No other coercions.
    if expected in ([],{}) and actual is None:
        return True
    return type(actual) is type(expected) and actual==expected


def verify_container(actual,resolved,container_id=None):
    """Verify real inspect, return retained plan only AFTER effective comparison."""
    expected=create_body(resolved);p=resolved.plan
    need(type(actual) is dict and type(actual.get('Id')) is str and CID.fullmatch(actual['Id']))
    if container_id is not None:need(actual['Id']==container_id)
    need(actual.get('Name')=='/'+p['name'] and actual.get('Image')==p['image'])
    need(actual.get('Path')==expected['Entrypoint'][0]
         and actual.get('Args')==expected['Entrypoint'][1:]+expected['Cmd'])
    cfg=actual.get('Config');host=actual.get('HostConfig')
    need(type(cfg) is dict and type(host) is dict)
    for key,value in expected.items():
        if key=='HostConfig':continue
        if key=='NetworkDisabled' and value is False and key not in cfg:continue
        need(key in cfg and _same(cfg[key],value))
    need(not cfg.get('Volumes') and not cfg.get('ExposedPorts') and not cfg.get('OnBuild'))
    for key,value in expected['HostConfig'].items():
        if key=='Sysctls' and not value and key not in host:continue
        # Docker 25 on cgroup v2 cannot disable the OOM killer and reports null for our False.
        if key=='OomKillDisable' and key in host and host[key] is None:continue
        if key=='Mounts':  # ReadOnly is left out of the answer when it is false
            need(type(host.get(key)) is list and all(type(m) is dict for m in host[key]))
            need(_same([dict({'ReadOnly':False},**m) for m in host[key]],value));continue
        need(key in host and _same(host[key],value))
    need(not host.get('DeviceCgroupRules') and not host.get('Annotations'))
    need(not host.get('Runtime') or host['Runtime']=='runc')
    need(not host.get('UTSMode') and not host.get('ContainerIDFile'))
    need(not host.get('StorageOpt') and not host.get('LxcConf'))
    mounts=actual.get('Mounts');need(type(mounts) is list and len(mounts)==len(host['Mounts']))
    by_target={m.get('Destination'):m for m in mounts};need(len(by_target)==len(mounts))
    for mount in expected['HostConfig']['Mounts']:
        m=by_target.get(mount['Target']);need(type(m) is dict)
        need(m.get('Type')=='bind' and m.get('Source')==mount['Source']
             and m.get('RW') is (not mount['ReadOnly']) and m.get('Propagation')=='rprivate')
    networks=(actual.get('NetworkSettings') or {}).get('Networks')
    need(type(networks) is dict and len(networks)==1)
    if p['role']=='tools':need(set(networks)=={'none'})
    need(actual.get('RestartCount')==0)
    state=actual.get('State');need(type(state) is dict)
    if p['role']!='tools':
        # Docker fills in the id when it connects the container at start. Until then
        # HostConfig.NetworkMode, compared above, is what names the network.
        found=next(iter(networks.values()));need(type(found) is dict)
        need(found.get('NetworkID')==resolved.network_id or (state.get('Status')=='created' and found.get('NetworkID') in (None,'')))
    need(state.get('Restarting') is False and state.get('Paused') is False and state.get('Dead') is False)
    return copy.deepcopy(p)
