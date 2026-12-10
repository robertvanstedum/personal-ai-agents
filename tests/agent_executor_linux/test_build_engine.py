"""Engine second (build) gate: anchored before CLI start, released once via Store.

Docker, FIFOs and the spool are synthetic seams; ordering and durable state are
the product code. Physical FIFO/loop-mount behaviour is proven on staging.
"""
from datetime import datetime,timedelta,timezone
import copy
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from core.mc_delegation_runner.container_backend import LaunchIntent
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux.adapter import LinuxEngine
from services.agent_executor_linux import adapter as adapter_module
from services.agent_executor_linux.config import ResolvedLaunch
from services.agent_executor_linux.docker_api import DockerAPI,Reply,EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups,PhysicalEvidence,CgroupWitness,digest
from services.agent_executor_build import gate as gate_module
from services.agent_executor_build import preparation
from services.agent_executor_build.materialize import canonical
from services.agent_executor_build.preparation import BuildPaths
from tests.agent_executor_linux.test_adapter import TestCustody
from tests.agent_executor_linux.test_config import inspect_document

RECEIPT='e'*64


def build_paths():
    ready={'schema':'minimoi.build-ready/1','launch_id':'x','workspace_identity':[1,2,65532,65532,0o700]}
    return BuildPaths(workspace='/private/launch/workspace',workspace_identity=(1,2,65532,65532,0o700),
        control='/private/launch/build',control_identity=(3,4,0,0,0o755),ready_identity=(3,5,65532,65532,0o600,1),
        configuration_sha256='c'*64,expected_ready_json=canonical(ready).decode(),
        base_snapshot='/private/bases/b/snapshot',base_tree='/private/bases/b/tree',
        config_directory='/private/launch/build-config',gate_directory='/private/launch/gate-build',
        gate_directory_identity=(3,6,0,0,0o755),gate_ready_identity=(3,7,0,65531,0o620,1),
        gate_release_identity=(3,8,0,65531,0o640,1))


def build_pair():
    profile=Profile('principal','repo','a'*40,'sha256:'+'1'*64,'sha256:'+'2'*64,'sha256:'+'3'*64,'sha256:'+'4'*64,
                    'sha256:'+'5'*64,'checkout','auth','relay',profile_id='claude-subscription-build-v1')
    intent=LaunchIntent(str(uuid4()),str(uuid4()),1,'principal','dev',profile.profile_id,profile.digest,'repo','a'*40,
                        'build it',(datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat(),60000,1024)
    paths=build_paths();result={}
    for role in ('cli','tools'):
        plan=profile.spec(intent,'operator',role)
        options={'checkout':'/retained/repository'} if role=='tools' else {
            'auth_home':'/private/worker-home','relay_directory':'/private/relay','brief_file':'/private/brief','network_id':'9'*64}
        result[role]=ResolvedLaunch(json.dumps(plan),f'minimoi-exec-{role}.slice',image_environment=('LANG=C.UTF-8',),
            gate_directory='/private/gate-'+role,gate_directory_identity=(1,100,0,0,0o755),
            gate_ready_identity=(1,101,0,plan['uid'],0o620,1),gate_release_identity=(1,102,0,plan['uid'],0o640,1),
            build=paths,**options)
    return intent,result


class BuildGate:
    """TEST ONLY host end of the CLI build-start FIFOs."""
    def __init__(self,log):self.log=log;self.phase='armed';self.on_release=lambda:None;self.on_ack=lambda:None
    def wait_ready(self,*,deadline):
        assert self.phase=='armed';self.log.append('build-ready');self.phase='ready'
    def release_once(self):
        assert self.phase=='ready';self.phase='attempted';self.log.append('build-release');self.on_release();self.phase='sent'
    def wait_ack(self,*,deadline):
        assert self.phase=='sent';self.log.append('build-ack');self.on_ack();self.phase='acknowledged'
    def close(self):self.log.append('build-close');self.phase='closed'


@pytest.fixture
def rig(tmp_path,monkeypatch):
    intent,pair=build_pair();owned=Store(tmp_path/'owner');cid={'cli':'a'*64,'tools':'b'*64}
    clock=SimpleNamespace(boot_id='synthetic-boot',now=lambda:datetime.now(timezone.utc),monotonic_ns=time.monotonic_ns)
    now=clock.monotonic_ns()
    row={'digest':intent.digest,'operator':'operator','stop':False,'ambiguous':False,'terminal':None,
         'boot':clock.boot_id,'until_wall':clock.now().timestamp()+300,'until_ns':now+300_000_000_000,
         'build_preparation':{'state':'preparing','until_ns':now+60_000_000_000,'receipt':None,'release_intent':False,
                              'release_sent':False,'acknowledged':False},
         'roles':{role:{'spec':r.plan,'create':True,'id':cid[role],'start':True,'started':False} for role,r in pair.items()}}
    owned.insert(intent.launch_id,row)
    docs={cid[role]:inspect_document(r,cid[role]) for role,r in pair.items()};log=[]
    def request(method,path,**kwargs):
        selected=path.split('/')[2];doc=docs[selected]
        if path.endswith('/json'):return Reply(200,json.dumps(doc).encode())
        if path.endswith('/start'):
            log.append('docker-start-'+('cli' if selected==cid['cli'] else 'tools'))
            doc['State'].update(Status='running',Running=True,Pid=123,StartedAt='2026-12-04T01:00:00Z');return Reply(204,b'')
        if '/kill?' in path:
            doc['State'].update(Status='exited',Running=False,Pid=0,ExitCode=137,FinishedAt='2026-12-04T01:00:01Z');return Reply(204,b'')
        raise AssertionError(path)
    api=DockerAPI('/run/docker.sock',version='1.45');monkeypatch.setattr(api,'request',request)
    class Registry:
        def prepare(self,plan,*,deadline):pass
        def resolve(self,plan,*,deadline):
            r=pair[plan['role']];assert r.plan==plan;return r
    physical=PhysicalEvidence(tmp_path/'physical') if (tmp_path/'physical').mkdir(mode=0o700) is None else None
    kernel=LinuxCgroups()
    monkeypatch.setattr(kernel,'capture',lambda c,plan,r,pid:CgroupWitness(c,digest(plan),'synthetic-boot',1,'0:1','/parent',2,3,pid,4,'/member'))
    monkeypatch.setattr(kernel,'empty',lambda witness,c,plan,r:witness is not None and witness.container_id==c)
    eng=LinuxEngine(api=api,ownership=owned,registry=Registry(),custodian=TestCustody(pair),evidence=physical,kernel=kernel,clock=clock)
    class FirstGate:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def wait_ready(self,*,deadline):pass
        def release_once(self):pass
        def wait_ack(self,*,deadline):pass
    monkeypatch.setattr(adapter_module,'open_gate',lambda resolved,deadline:FirstGate())
    gates=[]
    def open_build_gate(resolved,*,deadline,phase_deadline):
        assert resolved.plan['role']=='cli' and resolved.build==pair['cli'].build
        assert time.monotonic()<phase_deadline<=time.monotonic()+60
        log.append('build-gate-open');gate=BuildGate(log);gates.append(gate);return gate
    monkeypatch.setattr(gate_module.PreparationGate,'open',staticmethod(open_build_gate))
    spool={'receipt':None}
    def ready(paths):
        assert paths==pair['tools'].build;log.append('spool-read');return spool['receipt']
    monkeypatch.setattr(preparation,'ready',ready)
    def started(role):
        def mark(r):r['roles'][role].update(started=True)
        owned.update(intent.launch_id,mark)
    for role in ('tools','cli'):
        eng.start(cid[role],'build it' if role=='cli' else None);started(role)
    return SimpleNamespace(eng=eng,intent=intent,cid=cid,log=log,gates=gates,spool=spool,docs=docs,store=owned)


def phase(rig):return rig.store.get(rig.intent.launch_id)['build_preparation']


def test_cli_build_gate_is_anchored_before_cli_docker_start_and_kept(rig):
    assert rig.log.index('build-gate-open')<rig.log.index('docker-start-cli')
    assert rig.log.count('build-gate-open')==1 and list(rig.eng.build_gates)==[rig.cid['cli']]


def test_no_receipt_until_spool_is_complete_then_release_once(rig):
    assert rig.eng.build_ready(rig.cid['cli']) is None and 'build-ready' not in rig.log
    rig.spool['receipt']=RECEIPT
    assert rig.eng.build_ready(rig.cid['cli'])==RECEIPT
    assert phase(rig)['receipt'] is None  # reading is not recording
    rig.eng.release_build(rig.cid['cli'],RECEIPT)
    p=phase(rig)
    assert p=={**p,'state':'released','receipt':RECEIPT,'release_intent':True,'release_sent':True,'acknowledged':True}
    assert rig.log[-4:]==['build-ready','build-release','build-ack','build-close'] and rig.eng.build_gates=={}
    with pytest.raises(EngineUnavailable):rig.eng.release_build(rig.cid['cli'],RECEIPT)
    with pytest.raises(EngineUnavailable):rig.eng.build_ready(rig.cid['cli'])
    assert rig.log.count('build-release')==1


def test_controller_restart_cannot_release(rig):
    rig.spool['receipt']=RECEIPT
    rig.eng.build_gates.clear()  # a new process has no anchored host end
    with pytest.raises(EngineUnavailable):rig.eng.build_ready(rig.cid['cli'])
    with pytest.raises(EngineUnavailable):rig.eng.release_build(rig.cid['cli'],RECEIPT)
    assert 'build-release' not in rig.log and phase(rig)['receipt'] is None


def test_stop_between_release_intent_and_go_wins(rig,monkeypatch):
    rig.spool['receipt']=RECEIPT;rig.eng.build_ready(rig.cid['cli']);update=rig.store.update
    def stop_between(key,change):
        result=update(key,change)
        if change.__name__=='intent':update(key,lambda row:row.update(stop=True))
        return result
    monkeypatch.setattr(rig.store,'update',stop_between)
    with pytest.raises(EngineUnavailable):rig.eng.release_build(rig.cid['cli'],RECEIPT)
    p=phase(rig);assert p['release_intent'] and not p['release_sent'] and p['state']=='preparing'
    assert 'build-release' not in rig.log and rig.log[-1]=='build-close'


def test_lost_ack_is_not_released(rig):
    rig.spool['receipt']=RECEIPT;rig.eng.build_ready(rig.cid['cli'])
    rig.gates[0].on_ack=lambda:rig.store.update(rig.intent.launch_id,lambda row:row.update(until_wall=0))
    with pytest.raises(EngineUnavailable):rig.eng.release_build(rig.cid['cli'],RECEIPT)
    p=phase(rig);assert p['release_sent'] and not p['acknowledged'] and p['state']=='preparing'


@pytest.mark.parametrize('fault',['tools_exited','phase_expired','stopped','tools_stream'])
def test_readiness_needs_live_original_tools_and_phase(rig,fault):
    rig.spool['receipt']=RECEIPT
    if fault=='tools_exited':rig.docs[rig.cid['tools']]['State'].update(Status='exited',Running=False,Pid=0)
    elif fault=='phase_expired':rig.store.update(rig.intent.launch_id,lambda row:row['build_preparation'].update(until_ns=0))
    elif fault=='stopped':rig.store.update(rig.intent.launch_id,lambda row:row.update(stop=True))
    else:rig.eng.custodian.bad=True
    with pytest.raises(EngineUnavailable):rig.eng.build_ready(rig.cid['cli'])
    assert 'spool-read' not in rig.log


def test_wrong_receipt_is_refused_without_go(rig):
    rig.spool['receipt']=RECEIPT;rig.eng.build_ready(rig.cid['cli'])
    with pytest.raises(EngineUnavailable):rig.eng.release_build(rig.cid['cli'],'not-a-digest')
    assert 'build-release' not in rig.log


def test_stop_closes_the_anchored_gate(rig):
    rig.eng.stop(rig.cid['cli'])
    assert rig.eng.build_gates=={} and rig.log[-1]=='build-close'
