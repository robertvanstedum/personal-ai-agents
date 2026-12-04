"""Synthetic trusted-operator contract; no Docker, CLI, network or credentials."""
import json
import threading
import uuid
from dataclasses import replace
from datetime import datetime,timedelta,timezone
from concurrent.futures import ThreadPoolExecutor
import pytest
from core.mc_delegation_runner import container_backend as C, journal, runner, subscription

NOW=datetime(2026,12,3,12,tzinfo=timezone.utc)
BOOT=str(uuid.uuid4())
PROFILE='sha256:'+'a'*64


def intent():
    return C.LaunchIntent(str(uuid.uuid4()),str(uuid.uuid4()),1,'fixture','dev',C.PROFILE,PROFILE,'repo','a'*40,'inspect', (NOW+timedelta(minutes=5)).isoformat(),60000,1024)


def permit(i):
    return C.Permit(i.request_id,i.generation,(NOW+timedelta(seconds=45)).isoformat(),NOW.isoformat())


def observation(i,*,sequence=1,state='running',boot=BOOT,elapsed=1000000000,**over):
    stopped=state=='terminated'
    obs=C.Observation(i.launch_id,i.digest,'fixture-operator',boot,sequence,state,
        tuple(C.ContainerState(role,char*64,stopped,0 if stopped else None) for role,char in [('cli','1'),('tools','2')]),
        1000000000,1000000000+elapsed if stopped else None,
        b'{"type":"result","subtype":"success","is_error":false,"result":"synthetic answer"}' if stopped else b'',
        b'',stopped,False)
    return replace(obs,**over)


class SyntheticOperator:
    def __init__(self):self.launches=[];self.reads=[];self.stops=[];self.seq=0;self.current=None;self.lost=False
    def launch(self,i,p):
        self.launches.append(i);self.current=observation(i)
        if self.lost:raise C.OperatorUnavailable('lost reply')
        return self.current
    def reconcile(self,i,p=None):
        self.reads.append((i,p));return self.current
    def terminate(self,i,reason):
        self.stops.append((i,reason));self.current=observation(i,sequence=2,state='terminated');return self.current


def session(tmp_path,op=None):
    return C.Session(op or SyntheticOperator(),'fixture-operator',journal.Journal(tmp_path/'task.pending.jsonl'),now=lambda:NOW)


def test_write_ahead_before_operator_and_lost_ack_never_relaunch(tmp_path):
    s=session(tmp_path);i=intent();p=permit(i);op=s.operator;op.lost=True
    real=op.launch
    def launch(i,p):
        assert s.intent()==i
        assert s.journal.notes('usage')[-1]['fields']['amount'] is None
        return real(i,p)
    op.launch=launch
    with pytest.raises(C.OperatorUnavailable):s.start(i,p)
    restarted=session(tmp_path,op)
    assert restarted.start(i,p).state=='running'
    assert len(op.launches)==1 and op.reads[-1][0]==i
    with pytest.raises(C.ContractRefused,match='conflict'):restarted.start(replace(i,brief='changed'),p)


def test_two_controller_threads_launch_once(tmp_path):
    op=SyntheticOperator();a=session(tmp_path,op);b=session(tmp_path,op);i=intent();p=permit(i)
    with ThreadPoolExecutor(max_workers=2) as pool:
        out=list(pool.map(lambda s:s.start(i,p),[a,b]))
    assert len(op.launches)==1 and out[0]==out[1]

@pytest.mark.parametrize('change',[
    {'generation':True},{'environment':'prod'},{'profile_id':'build'}, {'profile_digest':'latest'},
    {'repository_id':'/host/home'}, {'commit':'main'}, {'brief':'x'*32769},
    {'cap_ms':0},{'cap_ms':1800001},{'output_limit_bytes':2097153},{'deadline':'2026-12-03'},
])
def test_intent_refuses_scope_and_bounds(change):
    with pytest.raises(C.ContractRefused):replace(intent(),**change)

@pytest.mark.parametrize('change',[
    {'generation':2},{'lease_until':NOW.isoformat()},
    {'checked_at':(NOW-timedelta(seconds=6)).isoformat()},
    {'checked_at':(NOW+timedelta(seconds=1)).isoformat()},
])
def test_stale_permit_never_launches(tmp_path,change):
    s=session(tmp_path);i=intent()
    with pytest.raises(C.ContractRefused):s.start(i,replace(permit(i),**change))
    assert s.operator.launches==[] and s.intent() is None

@pytest.mark.parametrize('change',[
    {'launch_id':str(uuid.uuid4())},{'intent_digest':'sha256:'+'b'*64}, {'operator_id':'worker'},
    {'sequence':True},{'state':'completed'},{'containers':()},
    {'stdout':b'x'*1025},{'logs_complete':1},{'started_ns':-1},
    {'ended_ns':2},{'operator_boot_id':'not-a-boot'},
])
def test_worker_forgery_and_malformed_observations_refused(tmp_path,change):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    with pytest.raises(C.ContractRefused):s.accept(replace(observation(i,sequence=2),**change))
    assert s.previous()['sequence']==1


def test_identity_swap_and_sequence_replay_conflict(tmp_path):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    for obs in [observation(i,sequence=0),observation(i,stdout=b'changed'),observation(i,sequence=2,containers=(C.ContainerState('cli','3'*64,False,None),C.ContainerState('tools','2'*64,False,None)))]:
        with pytest.raises(C.ContractRefused):s.accept(obs)


def test_only_confirmed_both_stopped_can_complete(tmp_path):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    done=s.accept(observation(i,sequence=2,state='terminated'))
    out=s.outcome(done,authority_valid=True)
    assert out['status']=='completed' and out['answer']=='synthetic answer'
    assert out['usage']=={'amount':0.016667,'unit':'minutes','children_stopped':True}
    with pytest.raises(C.ContractRefused):s.accept(observation(i,sequence=3))
    with pytest.raises(C.ContractRefused):s.accept(replace(done,sequence=3,ended_ns=done.ended_ns+1))

@pytest.mark.parametrize('kwargs,authority,status,known',[
    ({},False,'interrupted',True),({'logs_complete':False},True,'interrupted',True),
    ({'truncated':True},True,'interrupted',True),({'stdout':b'bad'},True,'failed',True),
    ({'elapsed':60000000001},True,'interrupted',True),
    ({'boot':str(uuid.uuid4())},True,'interrupted',False),
    ({'boot':str(uuid.uuid4()),'started_ns':None,'ended_ns':None},True,'interrupted',False),
])
def test_incomplete_untrusted_or_overrun_cannot_complete(tmp_path,kwargs,authority,status,known):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    obs=s.accept(observation(i,sequence=2,state='terminated',**kwargs))
    out=s.outcome(obs,authority_valid=authority)
    assert out['status']==status and (out['usage']['amount'] is not None)==known
    assert out['usage']['children_stopped'] is True


def test_partial_stop_cannot_claim_termination(tmp_path):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    bad=observation(i,sequence=2,state='terminated',containers=(C.ContainerState('cli','1'*64,True,0),C.ContainerState('tools','2'*64,False,None)))
    with pytest.raises(C.ContractRefused):s.accept(bad)
    assert s.outcome(observation(i),authority_valid=True)['usage']['children_stopped'] is False


def test_native_tools_disabled_fixed_external_relay():
    args=subscription.argv('/opt/claude/claude','inspect')
    assert args[args.index('--tools')+1]==''
    assert args[args.index('--allowedTools')+1:args.index('--disallowedTools')]==['mcp__research__research_read','mcp__research__research_list','mcp__research__research_search']
    config=json.loads(args[args.index('--mcp-config')+1])
    assert config=={'mcpServers':{'research':{'command':'/opt/executor-tools/stdio-relay','args':[]}}}
    assert subscription.invocation_qualified() is False

@pytest.mark.parametrize('precision',[1,6,28])
def test_minutes_rounding_does_not_depend_on_decimal_context(tmp_path,precision):
    from decimal import localcontext,InvalidOperation,Inexact,Rounded
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    obs=s.accept(observation(i,sequence=2,state='terminated',elapsed=600001000000))
    with localcontext() as ctx:
        ctx.prec=precision
        for signal in (InvalidOperation,Inexact,Rounded):ctx.traps[signal]=True
        out=s.outcome(obs,authority_valid=True)
    assert out['usage']['amount']==10.000017
    assert out['status']=='interrupted' # observed overrun is never discounted


def test_operator_nanoseconds_have_a_finite_integer_bound(tmp_path):
    s=session(tmp_path);i=intent();s.start(i,permit(i))
    with pytest.raises(C.ContractRefused,match='operator_time_invalid'):
        s.accept(observation(i,sequence=2,state='terminated',ended_ns=2**63))
