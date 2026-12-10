from dataclasses import replace
from datetime import datetime,timezone
import copy
import json

import pytest
from services.agent_executor_operator.store import Store
from services.agent_executor_linux.adapter import LinuxEngine,StreamStatus,Capture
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
    row={'digest':intent.digest,'operator':'operator','stop':False,'ambiguous':False,'terminal':None,
         'roles':{role:{'spec':r.plan,'create':True,'id':cid[role],'start':True,'started':False} for role,r in pair.items()}}
    owned.insert(intent.launch_id,row)
    docs={cid[role]:inspect_document(r,cid[role]) for role,r in pair.items()};calls=[]
    def request(method,path,**kwargs):
        calls.append((method,path,kwargs))
        if path.startswith('/images/'):
            r=next(r for r in pair.values() if r.plan['image'] in path)
            return Reply(200,json.dumps({'Id':r.plan['image'],'Config':{'Env':['LANG=C.UTF-8']}}).encode())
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
        def resolve(self,plan,*,deadline):
            r=pair[plan['role']];assert r.plan==plan;return r
    root=tmp_path/'physical';root.mkdir(mode=0o700);physical=PhysicalEvidence(root)
    kernel=LinuxCgroups()
    def capture(cid,plan,r,pid):
        return CgroupWitness(cid,digest(plan),'synthetic-boot',1,'0:1','/parent',2,3,pid,4,'/member')
    monkeypatch.setattr(kernel,'capture',capture)
    monkeypatch.setattr(kernel,'empty',lambda witness,cid,plan,r:witness is not None and witness.container_id==cid)
    custody=TestCustody(pair)
    eng=LinuxEngine(api=api,ownership=owned,registry=Registry(),custodian=custody,evidence=physical,kernel=kernel)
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
    assert result['stopped'] and not result['descendants_empty']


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
