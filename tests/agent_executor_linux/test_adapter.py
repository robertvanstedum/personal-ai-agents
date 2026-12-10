from dataclasses import replace
from datetime import datetime,timezone
import copy
import json
import time
from types import SimpleNamespace

import pytest
from services.agent_executor_operator.store import Store
from services.agent_executor_linux.adapter import LinuxEngine,StreamStatus,Capture
from services.agent_executor_linux import adapter as adapter_module
from services.agent_executor_linux.docker_api import DockerAPI,Reply,EngineUnavailable
from services.agent_executor_linux.physical import LinuxCgroups,PhysicalEvidence,CgroupWitness,digest
from tests.agent_executor_linux.test_config import resolved_pair,inspect_document


class TestCustody:
    __test__=False
    def __init__(self,pair):self.pair=pair;self.prepared=set();self.closed=[];self.briefs=[];self.bad=False;self.complete=True
    def prepare(self,resolved,cid,*,deadline):self.prepared.add(cid)
    def submit_brief(self,resolved,cid,brief,*,deadline):self.briefs.append((cid,brief))
    def status(self,cid,*,deadline):
        role='cli' if cid=='a'*64 else 'tools';p=self.pair[role].plan
        return StreamStatus(cid,digest(p),cid in self.prepared,cid in self.prepared,not self.bad,self.complete,False)
    def close_input(self,cid,*,deadline):self.closed.append(cid)
    def snapshot(self,cid,limit,*,deadline):return Capture(self.status(cid,deadline=deadline),b'answer'[:limit],b'')


@pytest.fixture
def engine(tmp_path,monkeypatch):
    intent,pair=resolved_pair();owned=Store(tmp_path/'owner');cid={'cli':'a'*64,'tools':'b'*64}
    clock=SimpleNamespace(boot_id='synthetic-boot',now=lambda:datetime.now(timezone.utc),monotonic_ns=time.monotonic_ns)
    row={'digest':intent.digest,'operator':'operator','stop':False,'ambiguous':False,'terminal':None,
         'boot':clock.boot_id,'until_wall':clock.now().timestamp()+300,'until_ns':clock.monotonic_ns()+300_000_000_000,
         'roles':{role:{'spec':r.plan,'create':True,'id':cid[role],'start':True,'started':False} for role,r in pair.items()}}
    owned.insert(intent.launch_id,row)
    docs={cid[role]:inspect_document(r,cid[role]) for role,r in pair.items()};calls=[]
    def request(method,path,**kwargs):
        calls.append((method,path,kwargs))
        if path.startswith('/images/'):
            r=next(r for r in pair.values() if r.plan['image'] in path)
            config=copy.deepcopy(inspect_document(r)['Config']);config['Env']=list(r.image_environment)
            return Reply(200,json.dumps({'Id':r.plan['image'],'Config':config}).encode())
        if '/create?' in path:return Reply(201,json.dumps({'Id':'c'*64,'Warnings':[]}).encode())
        selected=path.split('/')[2]
        if selected not in docs:
            matching=[d for d in docs.values() if d['Name']=='/'+selected]
            if not matching:return Reply(404,b'{}')
            doc=matching[0]
        else:doc=docs[selected]
        if path.endswith('/json'):return Reply(200,json.dumps(doc).encode())
        if path.endswith('/start'):
            doc['State'].update(Status='running',Running=True,Pid=123,StartedAt='2026-12-04T01:00:00Z')
            return Reply(204,b'')
        if '/kill?' in path:
            doc['State'].update(Status='exited',Running=False,Pid=0,ExitCode=137,FinishedAt='2026-12-04T01:00:01Z')
            return Reply(204,b'')
        raise AssertionError(path)
    api=DockerAPI('/run/docker.sock',version='1.45');monkeypatch.setattr(api,'request',request)
    class Registry:
        def prepare(self,plan,*,deadline):pass # TEST ONLY physical preparation seam
        def resolve(self,plan,*,deadline):
            r=pair[plan['role']];assert r.plan==plan;return r
    root=tmp_path/'physical';root.mkdir(mode=0o700);physical=PhysicalEvidence(root)
    kernel=LinuxCgroups()
    def capture(cid,plan,r,pid):
        return CgroupWitness(cid,digest(plan),'synthetic-boot',1,'0:1','/parent',2,3,pid,4,'/member')
    monkeypatch.setattr(kernel,'capture',capture)
    monkeypatch.setattr(kernel,'empty',lambda witness,cid,plan,r:witness is not None and witness.container_id==cid)
    custody=TestCustody(pair)
    eng=LinuxEngine(api=api,ownership=owned,registry=Registry(),custodian=custody,evidence=physical,kernel=kernel,clock=clock)
    class SyntheticGate:
        def __init__(self):self.events=[];self.on_ready=lambda:None;self.on_release=lambda:None;self.on_ack=lambda:None
        def __enter__(self):self.events.append('open');return self
        def __exit__(self,*args):self.events.append('close')
        def wait_ready(self,*,deadline):self.events.append('ready');self.on_ready()
        def release_once(self):self.events.append('release');self.on_release()
        def wait_ack(self,*,deadline):self.events.append('ack');self.on_ack()
    eng.test_gate=SyntheticGate() # Explicit synthetic seam; no product fallback.
    monkeypatch.setattr(adapter_module,'open_gate',lambda resolved,deadline:eng.test_gate)
    return eng,intent,pair,cid,docs,calls,custody


def test_start_exact_original_records_physical_identity_before_success(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.start(ids['cli'],'bounded brief')
    assert custody.briefs==[(ids['cli'],'bounded brief')]
    assert eng.evidence.load(ids['cli']).container_id==ids['cli']
    assert len([c for c in calls if c[0]=='POST'])==1
    # Ownership acknowledgment remains operator-only.
    assert eng.ownership.get(i.launch_id)['roles']['cli']['started'] is False


def test_created_exit_zero_is_not_termination(engine):
    eng,i,p,ids,docs,calls,custody=engine
    result=eng.inspect(ids['cli'])
    assert not result['stopped'] and not result['descendants_empty'] and result['exit_code'] is None


def test_stopped_without_original_cgroup_capture_is_unknown(engine):
    eng,i,p,ids,docs,calls,custody=engine
    docs[ids['cli']]['State'].update(Status='exited',StartedAt='2026-12-04T01:00:00Z',FinishedAt='2026-12-04T01:00:01Z')
    result=eng.inspect(ids['cli'])
    assert result['stopped'] and result['ran'] and not result['descendants_empty']
    eng.ownership.update(i.launch_id,lambda r:r.update(boot='an earlier boot'))
    assert eng.inspect(ids['cli'])['descendants_empty'] is True              # no process outlives the boot it ran in


def test_made_and_never_ran_is_its_own_answer(engine):
    eng,i,p,ids,docs,calls,custody=engine
    result=eng.inspect(ids['cli']);assert (result['stopped'],result['ran'],result['never_ran'])==(False,False,True)
    eng.start(ids['cli'],'brief');result=eng.inspect(ids['cli']);assert (result['ran'],result['never_ran'])==(False,False)
    eng.stop(ids['cli']);result=eng.inspect(ids['cli']);assert (result['ran'],result['never_ran'])==(True,False)


def test_unknown_start_delivery_is_never_retried(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;real=eng.api.request
    def lost(method,path,**kwargs):
        value=real(method,path,**kwargs)
        if path.endswith('/start'):raise EngineUnavailable('lost_ack')
        return value
    monkeypatch.setattr(eng.api,'request',lost)
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    assert docs[ids['cli']]['State']['Running'] is True
    assert len([c for c in calls if c[1].endswith('/start')])==1
    assert eng.evidence.load(ids['cli']) is None
    eng.stop(ids['cli'])
    assert docs[ids['cli']]['State']['ExitCode']==137


def test_foreign_or_changed_container_is_never_signaled(engine):
    eng,i,p,ids,docs,calls,custody=engine
    docs[ids['cli']]['Config']['User']='0'
    with pytest.raises(EngineUnavailable):eng.stop(ids['cli'])
    assert not [c for c in calls if c[0]=='POST']


def test_close_input_only_original_acknowledged_tools(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.start(ids['tools'],None)
    with pytest.raises(EngineUnavailable):eng.close_input(ids['tools'])
    eng.ownership.update(i.launch_id,lambda r:r['roles']['tools'].update(started=True))
    eng.close_input(ids['tools'])
    assert custody.closed==[ids['tools']]
    with pytest.raises(EngineUnavailable):eng.close_input(ids['cli'])


def test_tools_stream_failure_cannot_accept_cli_capture(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.start(ids['tools'],None);eng.start(ids['cli'],'brief')
    custody.bad=True
    out,err,complete,truncated=eng.logs(ids['cli'],100)
    assert out==b'answer' and not complete and truncated


def test_stop_retains_exact_id_and_requires_separate_inspection(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.start(ids['cli'],'brief');eng.stop(ids['cli'])
    result=eng.inspect(ids['cli'])
    assert result['stopped'] and result['descendants_empty'] and result['exit_code']==137
    assert all('/remove' not in c[1] for c in calls)


def test_create_uses_registered_immutable_image_never_pulls(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.ownership.update(i.launch_id,lambda r:r['roles']['cli'].update(id=None,start=False))
    assert eng.create(p['cli'].plan)=='c'*64
    sent=next(c for c in calls if c[0]=='POST')
    assert sent[2]['body']['Image']==p['cli'].plan['image']
    assert all('/images/create' not in c[1] for c in calls)


def test_registry_plan_substitution_is_refused(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine
    monkeypatch.setattr(eng.registry,'resolve',lambda plan,deadline:p['tools'])
    with pytest.raises(EngineUnavailable):eng.inspect(ids['cli'])


@pytest.mark.parametrize('expiry',['wall','monotonic','boot'])
def test_prepare_cannot_start_after_allocation_expires(engine,monkeypatch,expiry):
    eng,i,p,ids,docs,calls,custody=engine;prepare=custody.prepare
    def crosses_boundary(resolved,cid,*,deadline):
        prepare(resolved,cid,deadline=deadline)
        def expire(row):
            assert row['stop'] is False
            if expiry=='wall':row['until_wall']=eng.clock.now().timestamp()-1
            elif expiry=='monotonic':row['until_ns']=eng.clock.monotonic_ns()-1
            else:row['boot']='prior-boot'
        eng.ownership.update(i.launch_id,expire)
    monkeypatch.setattr(custody,'prepare',crosses_boundary)
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    assert not [c for c in calls if c[1].endswith('/start')]
    assert docs[ids['cli']]['State']['Status']=='created'
    assert eng.ownership.get(i.launch_id)['stop'] is False


def test_physical_stop_remains_possible_after_lease_expiry(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.start(ids['cli'],'brief')
    eng.ownership.update(i.launch_id,lambda row:row.update(until_wall=0,until_ns=0))
    eng.stop(ids['cli'])
    assert docs[ids['cli']]['State']['ExitCode']==137
    assert eng.inspect(ids['cli'])['descendants_empty'] is True


def test_create_rechecks_expiry_after_image_preflight(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;request=eng.api.request
    eng.ownership.update(i.launch_id,lambda row:row['roles']['cli'].update(id=None,start=False))
    def expires_during_image(method,path,**kwargs):
        result=request(method,path,**kwargs)
        if path.startswith('/images/'):
            eng.ownership.update(i.launch_id,lambda row:row.update(until_wall=0))
        return result
    monkeypatch.setattr(eng.api,'request',expires_during_image)
    with pytest.raises(EngineUnavailable):eng.create(p['cli'].plan)
    assert not [c for c in calls if c[0]=='POST']


@pytest.mark.parametrize('brief',['x'*32769,'contains\x00nul'])
def test_brief_matches_actual_sealed_helper_bounds(engine,brief):
    eng,i,p,ids,docs,calls,custody=engine
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],brief)
    assert not custody.briefs and not [c for c in calls if c[0]=='POST']


def test_physical_prepare_is_new_create_only_and_expiry_before_post_refuses(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;prepared=[]
    def prepare(plan,*,deadline):
        prepared.append(plan)
        eng.ownership.update(i.launch_id,lambda row:row.update(until_wall=0))
    monkeypatch.setattr(eng.registry,'prepare',prepare)
    eng.inspect(ids['cli']);eng.find(p['cli'].plan['name']);assert prepared==[]
    eng.ownership.update(i.launch_id,lambda row:row['roles']['cli'].update(id=None,start=False))
    with pytest.raises(EngineUnavailable):eng.create(p['cli'].plan)
    assert prepared==[p['cli'].plan] and not [c for c in calls if c[0]=='POST']


def test_expired_create_cannot_prepare_paths(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;prepared=[]
    monkeypatch.setattr(eng.registry,'prepare',lambda plan,deadline:prepared.append(plan))
    eng.ownership.update(i.launch_id,lambda row:row.update(until_wall=0))
    eng.ownership.update(i.launch_id,lambda row:row['roles']['cli'].update(id=None,start=False))
    with pytest.raises(EngineUnavailable):eng.create(p['cli'].plan)
    assert prepared==[] and not calls


def test_gate_records_original_identity_before_releasing_and_accepts_fast_exit(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;retain=eng.evidence.retain
    def retained(witness,*,deadline):
        retain(witness,deadline=deadline);eng.test_gate.events.append('durable-witness')
    monkeypatch.setattr(eng.evidence,'retain',retained)
    eng.test_gate.on_ack=lambda:docs[ids['cli']]['State'].update(Status='exited',Running=False,Pid=0,ExitCode=0,FinishedAt='2026-12-04T01:00:01Z')
    eng.start(ids['cli'],'brief')
    assert eng.test_gate.events==['open','ready','durable-witness','release','ack','close']
    role=eng.ownership.get(i.launch_id)['roles']['cli']
    assert role['gate_release_intent'] and role['gate_release_sent'] and role['gate_acknowledged']
    assert eng.inspect(ids['cli'])['descendants_empty'] and role['started'] is False


def test_stop_during_ready_never_releases_workload(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.test_gate.on_ready=lambda:eng.ownership.update(i.launch_id,lambda row:row.update(stop=True))
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    assert 'release' not in eng.test_gate.events and eng.test_gate.events[-1]=='close'
    assert eng.evidence.load(ids['cli']) is not None


def test_stop_between_durable_intent_and_release_wins(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine;update=eng.ownership.update
    def stop_between(key,change):
        result=update(key,change)
        if change.__name__=='intent':update(key,lambda row:row.update(stop=True))
        return result
    monkeypatch.setattr(eng.ownership,'update',stop_between)
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    entry=eng.ownership.get(i.launch_id)['roles']['cli']
    assert entry['gate_release_intent'] and not entry['gate_release_sent']
    assert 'release' not in eng.test_gate.events


def test_release_serializes_competing_stop_on_actual_store_lock(engine):
    import threading
    eng,i,p,ids,docs,calls,custody=engine;attempted=threading.Event();done=threading.Event();threads=[]
    def stop():
        attempted.set();eng.ownership.update(i.launch_id,lambda row:row.update(stop=True));done.set()
    def release():
        # Synchronization exists only in this synthetic write seam. Production
        # release_once performs one nonblocking write, never waits for a thread.
        thread=threading.Thread(target=stop);threads.append(thread);thread.start()
        assert attempted.wait(.2) and not done.is_set()
    eng.test_gate.on_release=release;eng.test_gate.on_ack=lambda:done.wait(.4)
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    for thread in threads:thread.join(timeout=1);assert not thread.is_alive()
    row=eng.ownership.get(i.launch_id);entry=row['roles']['cli']
    assert row['stop'] and entry['gate_release_sent'] and not entry['gate_acknowledged']
    assert eng.test_gate.events.count('release')==1


def test_ambiguous_go_is_never_reissued_even_when_transaction_rolls_back(engine):
    eng,i,p,ids,docs,calls,custody=engine
    def uncertain():raise OSError('synthetic lost write acknowledgment')
    eng.test_gate.on_release=uncertain
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    entry=eng.ownership.get(i.launch_id)['roles']['cli']
    assert entry['gate_release_intent'] and not entry['gate_release_sent']
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    assert eng.test_gate.events.count('release')==1
    assert len([c for c in calls if c[1].endswith('/start')])==1


def test_lost_ack_or_expired_authority_does_not_acknowledge(engine):
    eng,i,p,ids,docs,calls,custody=engine
    eng.test_gate.on_ack=lambda:eng.ownership.update(i.launch_id,lambda row:row.update(until_wall=0))
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    entry=eng.ownership.get(i.launch_id)['roles']['cli']
    assert entry['gate_release_sent'] and not entry['gate_acknowledged']
    eng.stop(ids['cli'])
    assert eng.inspect(ids['cli'])['descendants_empty']


def test_failed_durable_witness_never_releases(engine,monkeypatch):
    eng,i,p,ids,docs,calls,custody=engine
    def failed(*args,**kwargs):raise OSError('synthetic fsync failure')
    monkeypatch.setattr(eng.evidence,'retain',failed)
    with pytest.raises(EngineUnavailable):eng.start(ids['cli'],'brief')
    assert 'release' not in eng.test_gate.events
