"""Existing HostRuntime with explicit synthetic operator; never Docker/provider."""
from dataclasses import replace
import pytest
from core.mc_delegation_runner import container_backend as C, subscription, runner
from tests.mc_delegation_runner.test_host_runtime import FakeAuthority, make_rt, mirror, _reap, run_pass
from tests.mc_delegation_runner.test_container_backend import SyntheticOperator, observation, PROFILE

class CompletingOperator(SyntheticOperator):
    def reconcile(self,i,p=None):
        self.reads.append((i,p))
        if self.current.state!='terminated':self.current=observation(i,sequence=2,state='terminated')
        return self.current


def setup(tmp_path,mirror,monkeypatch,op):
    fake=FakeAuthority(mirror[1]);rid=fake.add('inspect',route=subscription.ROUTE,unit='minutes',reserved=1)
    fake.items[rid]['env'].update(actor='claude-code',scope='research')
    rt=make_rt(tmp_path,mirror[0],fake,roles=['worker'],capabilities=['repo:personal-ai-agents','scope:research','actor:claude-code'])
    rt.subscription_research=True
    rt.container_backend=C.Backend(op,'fixture-operator',PROFILE)
    from services.agent_executor_runtime.authority import LaunchAuthority
    from datetime import datetime,timezone
    authority=object.__new__(LaunchAuthority) # TEST ONLY explicit synthetic authority seam.
    def permit(intent):
        if fake.cancel_requested(intent.request_id,intent.generation) or not fake.renew(intent.request_id,intent.generation,runner_id=rt.runner_id):
            raise C.OperatorUnavailable('synthetic authority refused')
        until=datetime.fromtimestamp(fake.items[intent.request_id]['lease_until'],timezone.utc).isoformat()
        if C.timestamp(until)<=rt._now():raise C.OperatorUnavailable('synthetic lease expired')
        return C.Permit(intent.request_id,intent.generation,until,rt._now().isoformat())
    authority.permit=permit
    rt.container_authority=authority
    return fake,rid,rt


def test_real_runtime_completes_only_from_operator_evidence(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    out=run_pass(rt)
    assert out['state']=='completed',out
    result=fake.items[rid]['result']
    assert result['usage']=={'amount':0.0167,'unit':'minutes','children_stopped':True}
    assert rt.journal(rid+'-g1').calls()[-1]['args']['output_text']=='synthetic answer'
    assert len(op.launches)==1 and op.launches[0].request_id==rid
    assert C.timestamp(op.reads[0][1].lease_until)>=C.timestamp(rt._claim(rid+'-g1')['lease_until'])


def test_stop_never_becomes_completion_after_restart(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();op.lost=True
    fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    first=run_pass(rt)
    assert first['state']=='blocked' and len(op.launches)==1
    assert op.stops[0][1]=='protocol'
    again=run_pass(rt)
    assert again['state']=='interrupted',again
    assert len(op.launches)==1 and fake.items[rid]['result']['usage']['children_stopped'] is True


def test_operator_unavailable_retains_identity_and_blocks_new_claim(tmp_path,mirror,monkeypatch):
    class Missing(CompletingOperator):
        def launch(self,i,p):self.launches.append(i);raise C.OperatorUnavailable()
        def reconcile(self,i,p=None):self.reads.append((i,p));raise C.OperatorUnavailable()
        def terminate(self,i,r):self.stops.append((i,r));raise C.OperatorUnavailable()
    op=Missing();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    assert run_pass(rt)['state']=='blocked'
    old=op.launches[0]
    assert run_pass(rt)['state']=='blocked'
    assert len(op.launches)==1 and op.reads[0][0]==old
    assert fake.items[rid]['result'] is None
    assert rt._launch_usage(rid+'-g1') is None


def test_revocation_after_launch_terminates_exact_identity(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    launch=op.launch
    def revoke(i,p):
        obs=launch(i,p);fake.renew_ok=False;return obs
    op.launch=revoke
    out=run_pass(rt)
    assert out['state']=='interrupted',out
    assert op.stops==[(op.launches[0],'authority')]
    assert fake.items[rid]['result']['usage']['children_stopped'] is True


def test_stop_before_launch_does_not_call_operator(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    renew=fake.renew
    def stop(*a,**kw):
        value=renew(*a,**kw);rt.request_stop();return value
    fake.renew=stop
    out=run_pass(rt)
    assert out['state']=='refused' and op.launches==[]


@pytest.mark.parametrize('failures,state,asked',[(2,'completed',3),(99,'refused',3)])
def test_a_first_permit_is_asked_again_before_the_item_is_refused(tmp_path,mirror,monkeypatch,failures,state,asked):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op);permit=rt.container_authority.permit;before_launch=[]
    monkeypatch.setattr(runner,'CONTAINER_PERMIT_PAUSES_S',(0,0),raising=False)
    def busy(intent):
        if not op.launches:before_launch.append(intent)
        if len(before_launch)<=failures and not op.launches:raise C.OperatorUnavailable('the database was busy')
        return permit(intent)
    rt.container_authority.permit=busy
    assert run_pass(rt)['state']==state
    assert len(before_launch)==asked and len(set(before_launch))==1            # one launch identity, whatever it took
    assert len(op.launches)==(state=='completed')


def test_controller_restart_stops_original_running_pair(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    # First RPC reply is lost and stop RPC unavailable; next pass only reconciles.
    op.lost=True
    terminate=op.terminate
    def unavailable(i,r):raise C.OperatorUnavailable()
    op.terminate=unavailable
    assert run_pass(rt)['state']=='blocked'
    op.reconcile=lambda i,p=None:op.current
    op.terminate=terminate
    again=run_pass(rt)
    assert again['state']=='interrupted' and len(op.launches)==1
    assert op.stops[-1]==(op.launches[0],'restart')


def test_missing_backend_cannot_fake_recovery(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();op.lost=True;fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    assert run_pass(rt)['state']=='blocked'
    rt.container_backend=None
    assert run_pass(rt)['code']=='container_operator_unavailable'
    assert fake.items[rid]['result'] is None

@pytest.mark.parametrize('applied_before_loss',[True,False])
def test_lost_result_ack_replays_original_event_and_body(tmp_path,mirror,monkeypatch,applied_before_loss):
    from tests.mc_delegation_runner.test_host_runtime import Down
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    real=fake.result;seen=[]
    def lose(*a,**kw):
        seen.append(dict(kw))
        if len(seen)==1:
            if applied_before_loss:real(*a,**kw)
            raise Down('synthetic lost response')
        return real(*a,**kw)
    fake.result=lose
    first=run_pass(rt)
    assert first['state']=='completed' and first['delivered'] is False
    rt._block(rid+'-g1','container_result_pending')
    again=run_pass(rt)
    assert again['state']=='replayed',again
    assert len(seen)==2 and seen[0]==seen[1]
    assert not rt.blocked and not rt.blocked_since
    assert run_pass(rt)['state']!='blocked'
    assert len([c for c in rt.journal(rid+'-g1').calls() if c['kind']=='result'])==1
    assert fake.items[rid]['result']['status']=='completed' and len(op.launches)==1


def test_recovered_completion_cannot_bypass_clock_hold(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    rt.cfg.artifact_root.mkdir(parents=True,exist_ok=True)
    claim=rt._record_claim(fake.claim(rt.runner_id,[]))
    i=C.LaunchIntent(__import__('uuid').uuid4().__str__(),rid,1,rt.host.principal,'dev',C.PROFILE,PROFILE,
        'personal-ai-agents',mirror[1],'inspect',claim['envelope']['deadline'],60000,1024)
    session=rt.container_backend.session(rt.journal(claim['task']),rt._now)
    session.start(i,C.Permit(rid,1,claim['lease_until'],rt.at()))
    op.current=observation(i,sequence=2,state='terminated')
    session.accept(op.current)
    assert not any('container_stop_reason' in n['fields'] for n in session.journal.notes('usage'))
    checks=[]
    def held():
        checks.append(True)
        raise runner._ClockHold()
    monkeypatch.setattr(rt,'check_authority_clock',held)
    again=run_pass(rt)
    assert checks and again['state']=='interrupted'
    assert fake.items[rid]['result']['status']!='completed'
    assert len(op.launches)==1


def test_applied_result_without_close_marker_recovers_locally(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    assert run_pass(rt)['state']=='completed'
    task=rid+'-g1'
    runner._closed_path(rt.cfg,task).unlink() # crash between journal mark and close
    before=list(fake.events)
    rt._block(task,'container_result_pending')
    out=run_pass(rt)
    assert out['state']=='replayed' and runner._closed_path(rt.cfg,task).exists()
    assert list(fake.events)==before and len(op.launches)==1
    assert not rt.blocked and not rt.blocked_since


@pytest.mark.parametrize('condition,status,reason',[
    ('stop','cancelled','stop'),('deadline','timed_out','deadline'),
    ('lease','interrupted','authority'),('output','output_limit','output'),
])
def test_running_stop_deadline_lease_and_output_are_scoped(tmp_path,mirror,monkeypatch,condition,status,reason):
    from datetime import timedelta
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    real=op.launch
    def launched(i,p):
        obs=real(i,p)
        if condition=='stop':rt.request_stop()
        elif condition in ('deadline','lease'):
            now=rt._now()
            rt._now=lambda:now+timedelta(seconds=4000 if condition=='deadline' else 70)
        else:obs=replace(obs,truncated=True)
        op.current=obs
        return obs
    op.launch=launched
    out=run_pass(rt)
    assert out['state']==status,out
    assert op.stops==[(op.launches[0],reason)]
    assert len(op.launches)==1 and fake.items[rid]['result']['usage']['children_stopped'] is True


def test_operator_backend_without_enrolled_authority_cannot_open_live_gate(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    rt.container_authority=None
    assert run_pass(rt)['code']=='enrolled_container_authority_required'
    assert op.launches==[]

@pytest.mark.parametrize('answer,state,closed',[
    ({'answer':'stop','code':'grant_revoked'},'reconciled',True),
    ({'answer':'decide','code':'effect_unknown','decision_id':'synthetic'},'reconciled',True),
    ({'answer':'resume','generation':2},'owner_hold',False),
    ({'answer':'continue','generation':1},'owner_hold',False),
])
def test_final_result_refusal_reconciles_without_relaunch_or_new_result(tmp_path,mirror,monkeypatch,answer,state,closed):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    sent=[]
    def refuse(*args,**kw):
        sent.append(kw);return {'state':'refused','code':'grant_revoked','event_id':kw['event_id']}
    fake.result=refuse
    assert run_pass(rt)['state']=='completed'
    original=rt.journal(rid+'-g1').calls()[-1]
    assert original['mark']=='final'
    fake.answers.append(answer)
    out=run_pass(rt)
    assert out['state']==state and out['answer']==answer,out
    assert fake.reconciles[-1]['stage']['child']=='stopped'
    assert runner._closed_path(rt.cfg,rid+'-g1').exists()==closed
    assert len(sent)==1 and len(op.launches)==1
    assert len([c for c in rt.journal(rid+'-g1').calls() if c['kind']=='result'])==1
    assert not runner._claim_path(rt.cfg,rid+'-g2').exists()
    if closed:assert not rt.blocked


def test_pending_result_becoming_final_during_replay_reconciles_original_launch(tmp_path,mirror,monkeypatch):
    from tests.mc_delegation_runner.test_host_runtime import Down
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    sent=[]
    def lose_then_refuse(*args,**kw):
        sent.append(dict(kw))
        if len(sent)==1:
            raise Down('synthetic lost response')
        return {'state':'refused','code':'grant_revoked','event_id':kw['event_id']}
    fake.result=lose_then_refuse
    first=run_pass(rt)
    assert first['state']=='completed' and first['delivered'] is False
    task=rid+'-g1'
    assert rt.journal(task).pending()
    fake.answers.append({'answer':'stop','code':'grant_revoked'})
    out=run_pass(rt)
    assert out['state']=='reconciled',out
    assert len(sent)==2 and sent[0]==sent[1]
    assert fake.reconciles[-1]['stage']['child']=='stopped'
    assert runner._closed_path(rt.cfg,task).exists() and not rt.blocked
    calls=[c for c in rt.journal(task).calls() if c['kind']=='result']
    assert len(calls)==1 and calls[0]['mark']=='final'
    assert len(op.launches)==1 and not runner._claim_path(rt.cfg,rid+'-g2').exists()


def test_final_refusal_unknown_containment_still_reconciles_and_later_recovers(tmp_path,mirror,monkeypatch):
    op=CompletingOperator();fake,rid,rt=setup(tmp_path,mirror,monkeypatch,op)
    fake.result=lambda *a,**kw:{'state':'refused','code':'grant_revoked','event_id':kw['event_id']}
    assert run_pass(rt)['state']=='completed'
    read=op.reconcile;stop=op.terminate
    def unavailable(*a,**kw):raise C.OperatorUnavailable()
    op.reconcile=op.terminate=unavailable
    fake.answers.append({'answer':'stop','code':'superseded'})
    out=run_pass(rt)
    assert out['state']=='owner_hold' and out['code']=='container_termination_unknown'
    assert fake.reconciles[-1]['stage']['child']=='unverified'
    assert not runner._closed_path(rt.cfg,rid+'-g1').exists()
    op.reconcile,op.terminate=read,stop
    fake.answers.append({'answer':'stop','code':'superseded'})
    assert run_pass(rt)['state']=='reconciled'
    assert not rt.blocked and len(op.launches)==1
    assert len([c for c in rt.journal(rid+'-g1').calls() if c['kind']=='result'])==1
