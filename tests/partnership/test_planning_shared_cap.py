"""Two lead runtimes and a disposable shared task allowance. No model calls."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from core.lead_wake.runtime import Runtime
from core.lead_wake.inbox import Inbox
from services.helper_seats.spend import Ledger,CapReached


@pytest.mark.parametrize('same_work',[True,False])
@pytest.mark.parametrize('shared_mount',[True,False])
def test_two_lead_race_on_last_reservation(tmp_path,same_work,shared_mount):
    start=Barrier(2)
    def ledger(lead):
        return Ledger(tmp_path/('shared' if shared_mount else lead),daily_cap=1 if same_work else .05)
    def attempt(lead):
        rt=Runtime(inbox=Inbox(tmp_path/(lead+'.db'),None),reader=None,committer=None,
                   principal='owner',lead=lead,environment='dev',host=None,reviewer=None,
                   charters=None,ledger_for=lambda _:ledger(lead),review_bound=.05,review_reserve=.05)
        task=dict(task_id='TK-work' if same_work else 'TK-'+lead)
        start.wait(5)
        try:
            rt.reserve('OB-wake-'+('1' if lead=='mc' else '2')*40,task,None,
                       {'per_task_budget_usd':.10})
        except CapReached:
            return 'held'
        return 'reserved'
    with ThreadPoolExecutor(2) as pool:
        observed=sorted(pool.map(attempt,['mc','cos']))
    assert observed==(['held','reserved'] if shared_mount else ['reserved','reserved'])
    for lead in ['mc','cos']:
        assert ledger(lead).spent_today()==pytest.approx(.05)


@pytest.mark.parametrize('case',['capped','stop','lost','wrong_task','wrong_scope','complete'])
def test_wait_reserves_before_review(tmp_path,case):
    from types import SimpleNamespace
    from core.lead_wake.planning_wait import Request,PlanningWait
    from tests.partnership.test_lead_return_publication import rig
    from core.lead_wake.lane import Lane
    r=rig(tmp_path)
    host=r.dest.host
    host.execution_lane=Lane(tmp_path/'lanes',environment='dev',lead='cos',split=True)
    req=Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],r.p['source_turn_id'],
                'INIT-2026-0001','README.md','sha256:'+'a'*64)
    wait=PlanningWait(r.inbox,lambda _:r.allowed[0],lambda *_:dict(
        repository_commit='b'*40,revision=req.revision,document=req.document,
        initiative_id=req.initiative,content='sample'))
    ledger=Ledger(tmp_path/'shared',daily_cap=.05)
    if case=='capped':
        ledger.reserve('another',bound_usd=.05,task_spent=0,task_cap=.05,purpose='test',task_id='other')
    task=dict(task_id='wrong' if case=='wrong_task' else req.work,charter_ref='local')
    charter=SimpleNamespace(leads=['mc'] if case=='wrong_scope' else ['cos'],scopes=['personal'])
    runtime=Runtime(inbox=r.inbox,reader=SimpleNamespace(get=lambda *_:task),committer=None,
        principal=req.principal,lead=req.lead,environment=req.environment,host=host,reviewer=None,
        charters=SimpleNamespace(chartered=lambda ref:(charter,{'per_task_budget_usd':.1})),
        ledger_for=lambda _:ledger,review_bound=.05,review_reserve=.05)
    wait.register(req)
    assert wait.observe(req)
    source=lambda _:dict(r.p,charter_ref='local')
    calls=[]
    def invoke(*args):
        assert ledger.spent_today()==pytest.approx(.05)
        calls.append(req)
        if case=='lost':
            raise ConnectionError('no acknowledgement')
    if case=='stop':
        reserve=runtime.reserve
        def stop(*args):
            refund=reserve(*args)
            wait.cancel(req)
            return refund
        runtime.reserve=stop
    if case in ('wrong_task','wrong_scope','capped','lost'):
        with pytest.raises({'lost':ConnectionError,'capped':CapReached}.get(case,PermissionError)):
            wait.start_review(req,runtime,source,invoke)
    else:
        assert wait.start_review(req,runtime,source,invoke)==(case=='complete')
    if case in ('lost','complete'):
        assert not wait.start_review(req,runtime,source,invoke)
        assert calls==[req] and wait.status(req)=='completion_unknown'
    else:
        assert calls==[] and wait.status(req)==('cancelled' if case=='stop' else 'ready')
    assert ledger.spent_today()==pytest.approx(0 if case.startswith('wrong') or case=='stop' else .05)
