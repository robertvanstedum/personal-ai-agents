"""Disposable real PG/Journal: broker-only accounting, never HTTP activation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import json
from uuid import uuid4

import pytest

from tests.agent_provider_broker.test_provider_broker_authority_postgres import paid, dispatch, schema, case
from core.mc_delegation_dispatcher.paid_completion import PaidCompletionAuthority
from core.mc_delegation_dispatcher.store import PAID_FALLBACK_ROUTE
from core.minimoi_actions.context import ActionContractError


def response(**changes):
    body={'id':'msg_fixture','type':'message','role':'assistant','model':'test-model',
          'content':[{'type':'text','text':'Synthetic answer'}], 'stop_reason':'end_turn',
          'stop_sequence':None,'usage':{'input_tokens':100,'output_tokens':5}}
    body.update(changes)
    return json.dumps(body).encode()


def setup(paid):
    case,authority,rid,_=paid
    permit=dispatch(paid)
    broker=PaidCompletionAuthority(case.store,authority.profile)
    return case,broker,rid,permit


def expire_receipt(case):
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second'")


def totals(case):
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT reserved,observed,usage_hold FROM guild.mc_delegation_reservations')
        return cur.fetchone()


@pytest.mark.parametrize('route',[PAID_FALLBACK_ROUTE,'subscription.claude'])
@pytest.mark.parametrize('status',['completed','failed','cancelled'])
def test_worker_cannot_settle_paid_by_zero_usage_or_route_substitution(paid,route,status):
    c,b,rid,p=setup(paid)
    with c.store._tx() as cur:
        result=c.store._result_in(cur,rid,1,'mac-a',str(uuid4()),datetime.now(timezone.utc),
            status,[],{},'forged',route,{'unit':'usd','amount':Decimal(0),'children_stopped':True})
    assert result['code']=='paid_broker_required'
    assert totals(c)[:2]==(1,0)


def test_original_receipt_blocks_result_even_if_item_route_changed(paid):
    c,b,rid,p=setup(paid)
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute("UPDATE guild.mc_delegations SET route='subscription.claude' WHERE request_id=%s",(rid,))
    with c.store._tx() as cur:
        result=c.store._result_in(cur,rid,1,'mac-a',str(uuid4()),datetime.now(timezone.utc),
            'completed',[],{},None,'subscription.claude',{'unit':'usd','amount':Decimal(0),'children_stopped':True})
    assert result['code']=='paid_broker_required'
    assert totals(c)[:2]==(1,0)


def test_retains_response_while_receipt_busy_and_later_settles_once(paid):
    c,b,rid,p=setup(paid)
    assert b.record_response(rid,response())['state']=='pending_receipt'
    assert totals(c)[:2]==(1,0)
    expire_receipt(c)
    assert b.reconcile(rid)['state']=='settled'
    assert b.reconcile(rid)['state']=='already_settled'
    assert b.record_response(rid,response())['state']=='already_settled'
    assert totals(c)[:2]==(0,Decimal('.0004'))


def test_unknown_refines_once_and_preserves_another_hold(paid):
    c,b,rid,p=setup(paid)
    expire_receipt(c)
    assert b.record_ambiguous(rid)['state']=='usage_unknown'
    assert b.record_ambiguous(rid)['state']=='usage_unknown'
    assert totals(c)[:2]==(1,0)
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute("UPDATE guild.mc_delegation_reservations SET usage_hold=jsonb_set(usage_hold,'{items}',(usage_hold->'items') || '[{\"item_id\":\"another\",\"operation_id\":\"other\"}]'::jsonb)")
    assert b.record_response(rid,response())['state']=='settled'
    reserved,observed,hold=totals(c)
    assert reserved==0 and observed==Decimal('.0004')
    assert hold['items']==[{'item_id':'another','operation_id':'other'}]


@pytest.mark.parametrize('change',['stop','lease','generation','deadline'])
def test_late_observation_accounts_but_never_completes(paid,change):
    c,b,rid,p=setup(paid)
    if change=='stop':c.stop()
    elif change=='deadline':
        with c.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_delegations SET deadline=clock_timestamp()-interval '1 second' WHERE request_id=%s",(rid,))
    else:
        with c.connect() as conn,conn.cursor() as cur:
            cur.execute("UPDATE guild.mc_delegations SET "+
                ("generation=2" if change=='generation' else "lease_until=clock_timestamp()-interval '1 second'")+" WHERE request_id=%s",(rid,))
    expire_receipt(c)
    assert b.record_response(rid,response())['state']=='settled'
    with pytest.raises((ActionContractError,ValueError)):b.complete(rid)
    assert totals(c)[:2]==(0,Decimal('.0004'))
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state FROM guild.mc_delegations WHERE request_id=%s',(rid,))
        assert cur.fetchone()[0]!='completed'


def test_completed_result_is_broker_only_and_idempotent(paid):
    c,b,rid,p=setup(paid);expire_receipt(c)
    b.record_response(rid,response())
    assert b.complete(rid)['state']=='accepted'
    assert b.complete(rid)['state']=='already_applied'
    assert totals(c)[:2]==(0,Decimal('.0004'))


def test_conflicting_known_response_does_not_charge_twice(paid):
    c,b,rid,p=setup(paid);expire_receipt(c)
    b.record_response(rid,response())
    with pytest.raises(ActionContractError,match='response_conflict'):
        b.record_response(rid,response(id='msg_different'))
    assert totals(c)[:2]==(0,Decimal('.0004'))


@pytest.mark.parametrize('raw',[b'{',response(model='another'),response(usage={'input_tokens':100,'output_tokens':5,'cache_read_input_tokens':1})])
def test_unverified_response_preserves_unknown_exposure(paid,raw):
    c,b,rid,p=setup(paid);expire_receipt(c)
    assert b.record_response(rid,raw)['state']=='usage_unknown'
    assert totals(c)[:2]==(1,0)


def test_concurrent_reconcile_and_worker_release_cannot_double_account(paid):
    c,b,rid,p=setup(paid)
    b.record_response(rid,response());expire_receipt(c)
    def release():
        with c.store._tx() as cur:
            row=c.store._item(cur,rid)
            return c.store._release(cur,row,True)
    with ThreadPoolExecutor(4) as pool:
        results=list(pool.map(lambda n:b.reconcile(rid) if n%2 else release(),range(12)))
    assert totals(c)[:2]==(0,Decimal('.0004'))
    assert any(x.get('state')=='settled' for x in results)


@pytest.mark.parametrize('reservation',[{'state':'kept','kept':'children_unconfirmed','observed':0}, {'accounted':True}])
def test_worker_stop_does_not_release_dispatched_paid_exposure(paid,reservation):
    c,b,rid,p=setup(paid)
    with c.store._tx() as cur:
        row=c.store._item(cur,rid)
        row['reservation'].update(reservation)
        for _ in range(3):
            result=c.store._release(cur,row,True)
            assert result.get('state')!='settled'
    assert totals(c)[:2]==(1,0)


def test_accounting_transaction_failure_keeps_evidence_and_reservation(paid,monkeypatch):
    c,b,rid,p=setup(paid);expire_receipt(c)
    original=c.store._event
    def fail(cur,kind,**kw):
        if kind=='paid.settled':raise RuntimeError('fixture crash')
        return original(cur,kind,**kw)
    monkeypatch.setattr(c.store,'_event',fail)
    with pytest.raises(RuntimeError):b.record_response(rid,response())
    assert totals(c)[:2]==(1,0)
    monkeypatch.setattr(c.store,'_event',original)
    assert b.reconcile(rid)['state']=='settled'


@pytest.mark.parametrize('allocation',['.00001','.75001','.7499'])
def test_dispatch_refuses_nonrepresentable_or_insufficient_allocation(paid,allocation):
    c,authority,rid,_=paid
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute("UPDATE guild.mc_delegations SET reservation=jsonb_set(reservation,'{reserved}',%s::jsonb) WHERE request_id=%s",(allocation if not allocation.startswith('.') else '0'+allocation,rid))
    with pytest.raises(ActionContractError,match='paid_ledger_allocation_insufficient'):
        dispatch(paid)
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts');assert cur.fetchone()[0]==0


def test_sub_quantum_cost_never_rounds_to_zero(paid):
    c,b,rid,p=setup(paid);expire_receipt(c)
    b.record_response(rid,response(usage={'input_tokens':1,'output_tokens':1}))
    assert totals(c)[:2]==(0,Decimal('.0001'))
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT reservation FROM guild.mc_delegations WHERE request_id=%s',(rid,))
        assert Decimal(cur.fetchone()[0]['exact_observed'])==Decimal('.000018')


@pytest.mark.parametrize('change',['request','receipt_digest','receipt_grant','profile','epoch'])
def test_original_binding_change_refuses_observation_without_release(paid,change):
    from dataclasses import replace
    c,b,rid,p=setup(paid);expire_receipt(c)
    if change=='profile':b=PaidCompletionAuthority(c.store,replace(b.profile,model='another'))
    elif change=='epoch':
        from core.minimoi_actions.installation import EpochPin,InstallationAuthority
        with c.connect() as conn:
            InstallationAuthority().rotate(conn,c.pin,EpochPin(c.pin.installation,'dev',str(uuid4())))
    else:
        with c.connect() as conn,conn.cursor() as cur:
            if change=='request':
                cur.execute("UPDATE guild.mc_delegations SET brief=replace(brief,'Synthetic research','Changed research') WHERE request_id=%s",(rid,))
            elif change=='receipt_digest':
                cur.execute("UPDATE guild.mc_action_receipts SET request_digest=%s",('0'*64,))
            else:cur.execute("UPDATE guild.mc_action_receipts SET grant_id=%s",(str(uuid4()),))
    with pytest.raises((ActionContractError,ValueError)):b.record_response(rid,response())
    assert totals(c)[:2]==(1,0)


def test_max_tokens_is_accounted_failure_without_paid_retry(paid):
    c,b,rid,p=setup(paid);expire_receipt(c)
    b.record_response(rid,response(stop_reason='max_tokens'))
    assert b.complete(rid)['state']=='accepted'
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state,generation FROM guild.mc_delegations WHERE request_id=%s',(rid,))
        assert cur.fetchone()==('failed',1)
    with pytest.raises(ActionContractError):dispatch(paid)
    assert totals(c)[:2]==(0,Decimal('.0004'))


def test_original_day_receives_late_charge(paid):
    c,_,rid,_=paid
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute("UPDATE guild.mc_delegation_reservations SET day=day-1 RETURNING day")
        original=cur.fetchone()[0]
        cur.execute("UPDATE guild.mc_delegations SET reservation=jsonb_set(reservation,'{day}',%s::jsonb) WHERE request_id=%s",(json.dumps(original.isoformat()),rid))
    c,b,rid,p=setup(paid);expire_receipt(c)
    b.record_response(rid,response())
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT day,reserved,observed FROM guild.mc_delegation_reservations')
        assert cur.fetchall()==[(original,Decimal(0),Decimal('.0004'))]


def prepare_without_dispatch(paid,*,claim=False):
    c,a,rid,enabled=paid
    with enabled(),c.store._tx() as cur:
        with a._binding(cur,'mac-a',rid,1) as bound:
            c.store._grants.issue_paid(cur.connection,bound.definition,authority=bound)
            from core.mc_delegation_dispatcher.paid_invocation import POLICY
            c.store._grants.prepare_paid_effect(cur.connection,bound.context,bound.intent,
                current_policy_version=POLICY,authority=bound)
            if claim:
                c.store._receipts.claim(cur.connection,c.store.principal,'dev',bound.intent.operation_id,
                    'mac-a',mode='execute',authority=bound)


@pytest.mark.parametrize('prepared',[False,True,'claimed'])
def test_trusted_cancel_before_dispatch_releases_once_and_permanently_fences(paid,prepared):
    c,a,rid,enabled=paid
    if prepared:prepare_without_dispatch(paid,claim=prepared=='claimed')
    if prepared=='claimed':
        with c.connect() as conn,conn.cursor() as cur:
            cur.execute('SELECT state,generation,lease_hash IS NOT NULL,lease_mode FROM guild.mc_action_receipts')
            assert cur.fetchone()==('prepared',1,True,'execute')
    broker=PaidCompletionAuthority(c.store,a.profile)
    c.stop()
    assert broker.cancel_unstarted(rid)['state']=='cancelled_unstarted'
    assert broker.cancel_unstarted(rid)['state']=='already_cancelled'
    assert totals(c)[:2]==(0,0)
    with pytest.raises(ActionContractError,match='paid_cancelled_before_dispatch'):dispatch(paid)
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state,reservation FROM guild.mc_delegations WHERE request_id=%s',(rid,))
        state,res=cur.fetchone();assert state=='cancelled' and res['never_dispatched'] is True
        cur.execute('SELECT state,lease_hash FROM guild.mc_action_receipts')
        assert cur.fetchall()==([('cancelled',None)] if prepared else [])
        cur.execute('UPDATE guild.mc_delegations SET generation=2 WHERE request_id=%s',(rid,))
    with enabled(),pytest.raises(ActionContractError,match='paid_cancelled_before_dispatch'):
        a.dispatch_once('mac-a',rid,2)


@pytest.mark.parametrize('prepared',[False,True])
def test_cancel_vs_dispatch_has_one_serialized_winner(paid,prepared):
    import threading
    c,a,rid,_=paid
    if prepared:prepare_without_dispatch(paid)
    broker=PaidCompletionAuthority(c.store,a.profile)
    barrier=threading.Barrier(2)
    def run(kind):
        barrier.wait(timeout=5)
        try:
            if kind=='dispatch':dispatch(paid)
            else:broker.cancel_unstarted(rid)
            return kind
        except (ActionContractError,ValueError):return 'refused'
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(run,['dispatch','cancel']))
    assert results.count('refused')==1
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state FROM guild.mc_action_receipts')
        receipts=[r[0] for r in cur.fetchall()]
    if 'dispatch' in results:
        assert receipts==['dispatched'] and totals(c)[:2]==(1,0)
    else:
        assert receipts==(['cancelled'] if prepared else []) and totals(c)[:2]==(0,0)


@pytest.mark.parametrize('state',['dispatched','unknown','verified'])
def test_cancel_unstarted_never_releases_dispatched_exposure(paid,state):
    c,b,rid,p=setup(paid)
    if state=='unknown':expire_receipt(c);b.record_ambiguous(rid)
    elif state=='verified':expire_receipt(c);b.record_response(rid,response())
    before=totals(c)
    with pytest.raises(ActionContractError,match='paid_already_dispatched'):
        b.cancel_unstarted(rid)
    assert totals(c)==before


def test_unstarted_cancel_transaction_failure_does_not_release_or_cancel_receipt(paid,monkeypatch):
    c,a,rid,_=paid;prepare_without_dispatch(paid,claim=True)
    b=PaidCompletionAuthority(c.store,a.profile)
    original=c.store._close
    def fail(*args,**kwargs):raise RuntimeError('fixture crash')
    monkeypatch.setattr(c.store,'_close',fail)
    with pytest.raises(RuntimeError):b.cancel_unstarted(rid)
    assert totals(c)[:2]==(1,0)
    with c.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state,lease_hash IS NOT NULL FROM guild.mc_action_receipts')
        assert cur.fetchone()==('prepared',True)
    monkeypatch.setattr(c.store,'_close',original)
    assert b.cancel_unstarted(rid)['state']=='cancelled_unstarted'
    assert totals(c)[:2]==(0,0)
