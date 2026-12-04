"""Operator build preparation phase with the durable synthetic engine + watchdog."""
from datetime import timedelta
import multiprocessing
import time
from uuid import uuid4

import pytest
from services.agent_executor_operator.core import Operator
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from tests.agent_executor_operator.test_operator import Clock,Engine,contracts,monitor,qualified

RECEIPT='d'*64


class BuildEngine(Engine):
    """TEST ONLY: records the second-gate phase in the operator Store like LinuxEngine."""
    def __init__(self,path,store):
        super().__init__(path);self.store=store;self.receipt=None;self.calls=[];self.fail_release=False
    def build_ready(self,cid):
        self.calls.append('ready');return self.receipt
    def release_build(self,cid,receipt):
        self.calls.append('release')
        if self.fail_release:raise OSError('synthetic unknown GO')
        launch=next(k for k in self._launches() if self.store.get(k)['roles']['cli']['id']==cid)
        def released(row):
            p=row['build_preparation'];assert p['state']=='preparing' and p['receipt'] is None
            p.update(receipt=receipt,release_intent=True,release_sent=True,acknowledged=True,state='released')
        self.store.update(launch,released)
    def _launches(self):return [r['intent']['launch_id'] for r in self.store.active()]


@pytest.fixture
def build_rig(tmp_path):
    c=contracts();profile=Profile('synthetic-principal','synthetic-repo','a'*40,'sha256:'+'1'*64,'sha256:'+'2'*64,
        'sha256:'+'3'*64,'sha256:'+'4'*64,'sha256:'+'5'*64,'synthetic-checkout','synthetic-worker-auth','synthetic-relay',
        profile_id='claude-subscription-build-v1')
    boot=str(uuid4());clock=Clock(boot);store=Store(tmp_path/'ownership');engine=BuildEngine(tmp_path/'engine.sqlite',store)
    ctx=multiprocessing.get_context('spawn');stop=ctx.Event()
    process=ctx.Process(target=monitor,args=(str(store.root),engine.path,profile,boot,stop));process.start()
    deadline=time.monotonic()+4
    while store.heartbeat() is None and time.monotonic()<deadline:time.sleep(.02)
    assert store.heartbeat() is not None
    def operator():
        return Operator(contracts=c,store=store,engine=engine,profiles=(profile,),qualification=qualified,clock=clock,
                        operator_id='synthetic-operator')
    intent=c.LaunchIntent(str(uuid4()),str(uuid4()),1,profile.principal,'dev',profile.profile_id,profile.digest,
        profile.repository_id,profile.commit,'Synthetic brief',(clock.now()+timedelta(seconds=20)).isoformat(),10000,1024)
    def permit(seconds=8):return c.Permit(intent.request_id,1,(clock.now()+timedelta(seconds=seconds)).isoformat(),clock.now().isoformat())
    yield operator,intent,permit,engine,clock
    stop.set();process.join(4)
    if process.is_alive():process.kill();process.join(2)


def test_invocation_is_released_only_after_readiness(build_rig):
    operator,i,p,engine,_=build_rig;op=operator()
    assert op.launch(i,p()).state=='running' and op.preparation_status(i)=='preparing'
    assert engine.calls==['ready']
    op.reconcile(i,p());assert op.preparation_status(i)=='preparing' and 'release' not in engine.calls
    engine.receipt=RECEIPT;op.reconcile(i,p())
    assert op.preparation_status(i)=='invocation_released' and engine.calls.count('release')==1
    op.reconcile(i,p());op.reconcile(i,p())
    assert engine.calls.count('release')==1 and op.preparation_status(i)=='invocation_released'


def test_unknown_release_stops_the_original_pair(build_rig):
    operator,i,p,engine,_=build_rig;op=operator();op.launch(i,p())
    engine.receipt=RECEIPT;engine.fail_release=True
    result=op.reconcile(i,p())
    assert op.preparation_status(i)=='stopped' and result.state in ('stopping','unknown','terminated')
    engine.fail_release=False;op.reconcile(i,p())
    assert engine.calls.count('release')==1


def test_preparation_maximum_stops_without_release(build_rig):
    operator,i,p,engine,clock=build_rig;op=operator();op.launch(i,p())
    op.store.update(i.launch_id,lambda row:row['build_preparation'].update(until_ns=0))
    engine.receipt=RECEIPT;op.reconcile(i,p())
    assert op.preparation_status(i)=='stopped' and 'release' not in engine.calls


def test_new_operator_session_never_releases(build_rig):
    operator,i,p,engine,_=build_rig;operator().launch(i,p())
    engine.receipt=RECEIPT;restarted=operator();restarted.reconcile(i,p())
    assert restarted.preparation_status(i)=='stopped' and 'release' not in engine.calls
