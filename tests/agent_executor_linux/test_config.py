import copy
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import json
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent
from services.agent_executor_operator.profile import Profile
from services.agent_executor_linux.config import ResolvedLaunch,create_body,verify_container,verify_image
from services.agent_executor_linux.docker_api import EngineUnavailable


def resolved_pair():
    profile=Profile('principal','repo','a'*40,'sha256:'+'1'*64,'sha256:'+'2'*64,
                    'sha256:'+'3'*64,'sha256:'+'4'*64,'sha256:'+'5'*64,'checkout','auth','relay')
    intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',profile.profile_id,
                        profile.digest,'repo','a'*40,'inspect',(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
    result={}
    for role in ('cli','tools'):
        plan=profile.spec(intent,'operator',role)
        options={'checkout':'/retained/repository'} if role=='tools' else {
            'auth_home':'/private/worker-home','relay_directory':'/private/relay',
            'brief_file':'/private/brief','network_id':'9'*64}
        result[role]=ResolvedLaunch(json.dumps(plan),f'minimoi-exec-{role}.slice',
            image_environment=('LANG=C.UTF-8',),gate_directory='/private/gate-'+role,
            gate_directory_identity=(1,100,0,0,0o755),
            gate_ready_identity=(1,101,0,plan['uid'],0o620,1),
            gate_release_identity=(1,102,0,plan['uid'],0o640,1),**options)
    return intent,result


def inspect_document(resolved,cid='a'*64):
    body=create_body(resolved)
    return {'Id':cid,'Name':'/'+resolved.plan['name'],'Image':body['Image'],
        'Path':body['Entrypoint'][0],'Args':body['Entrypoint'][1:]+body['Cmd'],
        'Config':{k:copy.deepcopy(v) for k,v in body.items() if k!='HostConfig'},
        'HostConfig':copy.deepcopy(body['HostConfig']),
        'Mounts':[{'Type':'bind','Source':m['Source'],'Destination':m['Target'],
                   'RW':not m['ReadOnly'],'Propagation':'rprivate'} for m in body['HostConfig']['Mounts']],
        'NetworkSettings':{'Networks':{'none':{}} if resolved.plan['role']=='tools' else {'qualified':{'NetworkID':resolved.network_id}}},
        'RestartCount':0,'State':{'Running':False,'Restarting':False,'Paused':False,'Dead':False,
            'Status':'created','ExitCode':0,'Pid':0,'StartedAt':'0001-01-01T00:00:00Z','FinishedAt':'0001-01-01T00:00:00Z'}}


@pytest.mark.parametrize('role',['cli','tools'])
def test_create_and_actual_inspect_agree(role):
    _,pair=resolved_pair();r=pair[role]
    assert verify_container(inspect_document(r),r)==r.plan
    assert create_body(r)['HostConfig']['LogConfig']['Type']=='none'


@pytest.mark.parametrize('mutation',[
    lambda x:x['HostConfig'].update(Privileged=True),
    lambda x:x['HostConfig'].update(CapAdd=['SYS_ADMIN']),
    lambda x:x['HostConfig'].update(PidMode='host'),
    lambda x:x['HostConfig'].update(CgroupnsMode='host'),
    lambda x:x['HostConfig'].update(Devices=[{'PathOnHost':'/dev/mem'}]),
    lambda x:x['HostConfig'].update(MaskedPaths=[]),
    lambda x:x['HostConfig'].update(ReadonlyPaths=[]),
    lambda x:x['HostConfig'].update(Cgroup='container:other'),
    lambda x:x['HostConfig'].update(Annotations={'runtime.hook':'unexpected'}),
    lambda x:x['HostConfig'].update(SecurityOpt=['seccomp=unconfined']),
    lambda x:x['HostConfig'].update(RestartPolicy={'Name':'always','MaximumRetryCount':0}),
    lambda x:x['HostConfig'].update(AutoRemove=True),
    lambda x:x['HostConfig'].update(Binds=['/var/run/docker.sock:/socket']),
    lambda x:x['Config']['Env'].append('API_KEY=secret'),
    lambda x:x['Config'].update(Volumes={'/escape':{}}),
    lambda x:x['Config'].update(User='0'),
    lambda x:x['Config'].update(Cmd=['/bin/sh']),
    lambda x:x['Mounts'][0].update(Source='/Users/owner'),
    lambda x:x.update(RestartCount=1),
    lambda x:x['State'].update(Restarting=True),
])
def test_effective_config_substitutions_refused(mutation):
    _,pair=resolved_pair();r=pair['cli'];actual=inspect_document(r);mutation(actual)
    with pytest.raises(EngineUnavailable):verify_container(actual,r)


def test_tools_cannot_gain_network_or_writable_checkout():
    _,pair=resolved_pair();r=pair['tools'];actual=inspect_document(r)
    actual['Mounts'][0]['RW']=True
    with pytest.raises(EngineUnavailable):verify_container(actual,r)
    actual=inspect_document(r);actual['NetworkSettings']['Networks']={'external':{'NetworkID':'9'*64}}
    with pytest.raises(EngineUnavailable):verify_container(actual,r)


def as_docker_25_answers(resolved):
    """The three places where a cgroup v2 host's answer to inspect differs from the request."""
    actual=inspect_document(resolved);actual['HostConfig']['OomKillDisable']=None
    for m in actual['HostConfig']['Mounts']:
        if not m['ReadOnly']:del m['ReadOnly']
    if resolved.plan['role']=='cli':actual['NetworkSettings']['Networks']['qualified']['NetworkID']=''
    return actual


@pytest.mark.parametrize('role',['cli','tools'])
def test_answer_of_docker_25_on_cgroup_v2_is_accepted(role):
    _,pair=resolved_pair();r=pair[role];assert verify_container(as_docker_25_answers(r),r)==r.plan


@pytest.mark.parametrize('role,change',[
    ('cli',lambda x:x['HostConfig'].update(OomKillDisable=True)),
    ('cli',lambda x:x['HostConfig'].pop('OomKillDisable')),
    ('cli',lambda x:[m.pop('ReadOnly',None) for m in x['HostConfig']['Mounts']]),       # a read-only mount became writable
    ('tools',lambda x:[m.pop('ReadOnly',None) for m in x['HostConfig']['Mounts']]),
    ('cli',lambda x:x['HostConfig'].update(Mounts=None)),
    ('cli',lambda x:x['State'].update(Status='running',Running=True)),                  # running without the network's id
    ('cli',lambda x:x['State'].update(Status='exited')),
    ('cli',lambda x:x['HostConfig'].update(NetworkMode='bridge')),
    ('cli',lambda x:x['NetworkSettings']['Networks']['qualified'].update(NetworkID='8'*64))])
def test_nothing_else_about_that_answer_is_relaxed(role,change):
    _,pair=resolved_pair();r=pair[role];actual=as_docker_25_answers(r);change(actual)
    with pytest.raises(EngineUnavailable):verify_container(actual,r)


@pytest.mark.parametrize('env',[('LD_PRELOAD=/evil',),('PATH=/checkout',),('HOME=/root',),('PYTHONPATH=/checkout',),('LANG=C.UTF-8','LANG=C.UTF-8')])
def test_image_env_is_exact_source_allowlist(env):
    _,pair=resolved_pair()
    with pytest.raises(EngineUnavailable):create_body(replace(pair['cli'],image_environment=env))


def test_image_import_defaults_cannot_add_authority():
    _,pair=resolved_pair();r=pair['cli']
    img={'Id':r.plan['image'],'Config':copy.deepcopy(inspect_document(r)['Config'])}
    img['Config']['Env']=list(r.image_environment)
    verify_image(img,r)
    for key,value in [('Env',['TOKEN=secret']),('Volumes',{'/new':{}}),('OnBuild',['RUN unexpected']),('Healthcheck',{'Test':['CMD','sh']})]:
        bad=copy.deepcopy(img);bad['Config'][key]=value
        with pytest.raises(EngineUnavailable):verify_image(bad,r)


def test_only_documented_omitempty_defaults_normalize():
    _,pair=resolved_pair();r=pair['cli'];actual=inspect_document(r)
    del actual['HostConfig']['Sysctls'];del actual['Config']['NetworkDisabled']
    assert verify_container(actual,r)==r.plan
    del actual['HostConfig']['ReadonlyRootfs']
    with pytest.raises(EngineUnavailable):verify_container(actual,r)


def test_actual_pair_helper_paths_and_zero_extra_arguments():
    from services.agent_executor_operator.engine import TOOLS_ARGV
    _,pair=resolved_pair();cli=create_body(pair['cli']);tools=create_body(pair['tools'])
    assert cli['Entrypoint']==['/opt/executor-tools/cli-gated-entrypoint'] and cli['Cmd']==[]
    assert tools['Entrypoint']==['/opt/executor-tools/tools-gated-entrypoint'] and tools['Cmd']==[]
    assert cli['WorkingDir']==tools['WorkingDir']=='/work'
    assert 'HOME=/work' in cli['Env'] and 'LC_ALL=C.UTF-8' in cli['Env']
    assert {m['Target']:m['ReadOnly'] for m in cli['HostConfig']['Mounts']}=={
        '/work':False,'/run/research':True,'/run/research/brief.txt':True,'/run/executor-start':True}


@pytest.mark.parametrize('field,value',[
    ('gate_directory',None),('gate_directory','/private/worker-home/escape'),
    ('gate_directory_identity',(1,1,65531,0,0o755)),
    ('gate_ready_identity',(1,1,0,65531,0o620,2)),
    ('gate_release_identity',(1,1,0,65531,0o660,1)),
])
def test_gate_paths_and_retained_role_identities_are_required(field,value):
    _,pair=resolved_pair();r=replace(pair['cli'],**{field:value})
    with pytest.raises(EngineUnavailable):create_body(r)


def test_each_role_mounts_only_its_gate_readonly():
    _,pair=resolved_pair()
    for role,resolved in pair.items():
        body=create_body(resolved);gate=[m for m in body['HostConfig']['Mounts'] if m['Target']=='/run/executor-start']
        assert len(gate)==1 and gate[0]['Source']==resolved.gate_directory and gate[0]['ReadOnly']
        changed=inspect_document(resolved);changed['Mounts'][-1]['RW']=True
        with pytest.raises(EngineUnavailable):verify_container(changed,resolved)
