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
            image_environment=('LANG=C.UTF-8',),**options)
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


@pytest.mark.parametrize('env',[('LD_PRELOAD=/evil',),('PATH=/checkout',),('HOME=/root',),('PYTHONPATH=/checkout',),('LANG=C.UTF-8','LANG=C.UTF-8')])
def test_image_env_is_exact_source_allowlist(env):
    _,pair=resolved_pair()
    with pytest.raises(EngineUnavailable):create_body(replace(pair['cli'],image_environment=env))


def test_image_import_defaults_cannot_add_authority():
    _,pair=resolved_pair();r=pair['cli']
    img={'Id':r.plan['image'],'Config':{'Env':['LANG=C.UTF-8']}}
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
