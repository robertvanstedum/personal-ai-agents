"""Actual canonical Store/ResolvedLaunch, synthetic API/peer/kernel observations."""
from dataclasses import replace
import json
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4
import pytest
import services
# Read-only root-owned integration dependency; never copy/edit Linux package.
ROOT=Path('/Users/vanstedum/Projects/personal-ai-agents/_working/init0024-foundation-dev')
if not (Path(services.__file__).parent/'agent_executor_linux').exists():services.__path__.append(str(ROOT/'services'))
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_linux.config import ResolvedLaunch
from services.agent_executor_linux.docker_api import DockerAPI
from services.agent_executor_linux.physical import PhysicalEvidence,LinuxCgroups,CgroupWitness
from services.agent_executor_streams.authority import Authority,digest
from services.agent_executor_streams import authority as module
from services.agent_executor_streams.wire import Unavailable,OUTPUT
CID='a'*64

@pytest.fixture
def canonical(tmp_path,monkeypatch):
    p=Profile('principal','repo','a'*40,*['sha256:'+str(n)*64 for n in range(1,6)],'checkout','auth','relay')
    intent=SimpleNamespace(launch_id=str(uuid4()),digest='sha256:'+'8'*64)
    plan=p.spec(intent,'operator','cli')
    resolved=ResolvedLaunch(json.dumps(plan),'minimoi-exec-cli.slice',auth_home='/retained/auth',relay_directory='/retained/relay',brief_file='/retained/brief',network_id='9'*64,image_environment=('LANG=C.UTF-8',),
        gate_directory='/retained/gate',gate_directory_identity=(1,1,0,0,0o755),
        gate_ready_identity=(1,2,0,65531,0o620,1),gate_release_identity=(1,3,0,65531,0o640,1))
    owned=Store(tmp_path/'owner')
    row=dict(operator='operator',digest=intent.digest,stop=False,ambiguous=False,terminal=None,boot='boot',until_ns=time.monotonic_ns()+10**11,until_wall=time.time()+100,
             intent={'brief':'synthetic','output_limit_bytes':OUTPUT},roles={'cli':{'id':CID,'spec':plan,'create':True,'start':True,'started':False}})
    owned.insert(intent.launch_id,row)
    registry=SimpleNamespace(resolve=lambda plan,deadline:resolved)
    physical=tmp_path/'evidence';physical.mkdir(mode=0o700);evidence=PhysicalEvidence(physical);kernel=LinuxCgroups();monkeypatch.setattr(kernel,'_boot',lambda:'boot')
    authority=Authority(owned,registry,DockerAPI('/not-used',version='1.44'),evidence,kernel)
    return authority,intent,resolved

def test_actual_store_exact_identity_cap_and_retained_terminal_readback(canonical):
    a,i,r=canonical
    assert a.pin(CID,time.monotonic()+1)==digest(r.plan)
    row,_,_=a.resolve(CID,digest(r.plan),time.monotonic()+1,True);assert row['intent']['output_limit_bytes']==OUTPUT
    a.ownership.update(i.launch_id,lambda row:row.update(stop=True,terminal='terminated'))
    a.resolve(CID,digest(r.plan),time.monotonic()+1)
    with pytest.raises(Unavailable):a.resolve(CID,digest(r.plan),time.monotonic()+1,True)
    with pytest.raises(Unavailable):a.resolve(CID,'sha256:'+'0'*64,time.monotonic()+1)

def test_stop_during_registry_wait_checked_after_wait(canonical):
    a,i,r=canonical
    def changed(plan,deadline):a.ownership.update(i.launch_id,lambda row:row.update(stop=True));return r
    a.registry.resolve=changed
    with pytest.raises(Unavailable):a.resolve(CID,digest(r.plan),time.monotonic()+1,True)

@pytest.mark.parametrize('field,value',[('until_wall',0),('until_ns',0),('boot','other'),('ambiguous',True)])
def test_current_expiry_and_original_boot(canonical,field,value):
    a,i,r=canonical;a.ownership.update(i.launch_id,lambda row:row.update({field:value}))
    with pytest.raises(Unavailable):a.resolve(CID,digest(r.plan),time.monotonic()+1,True)

@pytest.mark.parametrize('kind',['uid','missing','member','reused'])
def test_peer_original_uid_cgroup_and_pid_reuse(canonical,monkeypatch,kind):
    a,i,r=canonical;w=CgroupWitness(CID,digest(r.plan),'boot',1,'0:1','/parent',2,3,10,99,'/member')
    monkeypatch.setattr(module,'peer',lambda sock:(20,0 if kind=='uid' else 65531,1))
    monkeypatch.setattr(a.evidence,'load',lambda *args,**kwargs:None if kind=='missing' else w)
    calls=[]
    def capture(*args):
        calls.append(1);return replace(w,pid=20,start_ticks=100+int(kind=='reused' and len(calls)>1),member_path='/wrong' if kind=='member' else '/member')
    monkeypatch.setattr(a.kernel,'capture',capture)
    with pytest.raises(Unavailable):a.bridge_peer(object(),CID,digest(r.plan),time.monotonic()+1)

def test_peer_valid_original_scope_descendant(canonical,monkeypatch):
    a,i,r=canonical;w=CgroupWitness(CID,digest(r.plan),'boot',1,'0:1','/parent',2,3,10,99,'/member')
    monkeypatch.setattr(module,'peer',lambda sock:(20,65531,1));monkeypatch.setattr(a.evidence,'load',lambda *args,**kwargs:w)
    monkeypatch.setattr(a.kernel,'capture',lambda *args:replace(w,pid=20,start_ticks=101))
    a.bridge_peer(object(),CID,digest(r.plan),time.monotonic()+1)
