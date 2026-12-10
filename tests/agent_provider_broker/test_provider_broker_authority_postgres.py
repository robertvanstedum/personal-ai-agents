"""Real enrolled Journal/PG binding; synthetic allocation, no provider or gate activation.

The route gate is bypassed ONLY while the tested broker authority executes. The
fixture seeds an allocation explicitly; it does not qualify ordinary paid claims.
Existing paid-ceiling suites separately exercise allocation admission accounting.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType
from uuid import uuid4
import json

import pytest

from tests.partnership.test_enrolled_harness_postgres import schema, case
from tests.partnership.test_harness_port_postgres import card
from core.canonical_json import canonical_bytes
from core.mc_delegation_dispatcher.paid_invocation import PaidInvocationAuthority, CAPABILITY, SCHEMA
from core.mc_delegation_dispatcher.store import Route, PAID_FALLBACK_ROUTE
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import GrantStore, CapabilityRule
from services.agent_provider_broker.profile import Profile


@pytest.fixture
def paid(case,monkeypatch):
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('TRUNCATE guild.mc_action_events,guild.mc_action_receipts CASCADE')
    p=Profile('fixture','test-model','fixture-evidence','a'*64,
        datetime.now(timezone.utc)+timedelta(minutes=10),200000,10000,'3','15')
    doc=card();doc['briefs']['build']=canonical_bytes({'schema':SCHEMA,'profile_digest':p.fingerprint,
        'request':{'model':p.model,'max_tokens':10,'messages':[{'role':'user','content':'Synthetic research'}]}}).decode()
    doc['workers']['builder'].update(route=PAID_FALLBACK_ROUTE,amount='1')
    case.store.authority=replace(case.store.authority,launch_closure='verified',
        routes=MappingProxyType({PAID_FALLBACK_ROUTE:Route('usd',('fakework',),Decimal('2'),Decimal('10'),False)}))
    case.store._grants=GrantStore({**case.store._grants._catalogue,CAPABILITY:CapabilityRule(1,True,False)})
    case.scope.activate(case.connect);case.request(doc=doc)
    assert case.send()=='acknowledged'
    # Privileged disposable fixture only: simulate an existing committed claim
    # while leaving all product paid-claim gates untouched and closed.
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute("SELECT request_id FROM guild.mc_delegations WHERE card_id=%s",(doc['card_id'],))
        rid=str(cur.fetchone()[0])
        cur.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Chicago')::date")
        day=cur.fetchone()[0]
        res={'requested':1,'reserved':1,'unit':'usd','day':day.isoformat()}
        cur.execute("UPDATE guild.mc_delegations SET state='claimed',runner_id='mac-a',generation=1,lease_until=clock_timestamp()+interval '60 seconds',reservation=%s::jsonb WHERE request_id=%s",(json.dumps(res),rid))
        cur.execute("INSERT INTO guild.mc_delegation_reservations(environment,route,day,unit,reserved,cap) VALUES('dev',%s,%s,'usd',1,10)",(PAID_FALLBACK_ROUTE,day))
    in_broker=ContextVar('fixture_paid_broker',default=False)
    monkeypatch.setattr(case.store,'_paid_invocation_refusal',lambda:None if in_broker.get() else 'paid_provider_unqualified')
    monkeypatch.setattr(case.store,'_paid_profile_refusal',lambda cur,digest,now:None if digest==p.fingerprint and in_broker.get() else 'unqualified',raising=False)
    authority=PaidInvocationAuthority(case.store,p)
    @contextmanager
    def enabled():
        token=in_broker.set(True)
        try:yield
        finally:in_broker.reset(token)
    return case,authority,rid,enabled


def dispatch(fixture):
    case,authority,rid,enabled=fixture
    with enabled():return authority.dispatch_once('mac-a',rid,1)


def test_one_receipt_and_original_reservation_never_resend(paid):
    case,authority,rid,enabled=paid
    result=dispatch(paid)
    assert result.maximum_usd==Decimal('0.75')
    with pytest.raises(ActionContractError):dispatch(paid)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state,reservation_ids FROM guild.mc_action_receipts WHERE operation_id=%s',(result.operation_id,))
        assert cur.fetchone()==('dispatched',[rid])
        cur.execute("SELECT consumed_operations FROM guild.mc_action_grants WHERE definition->>'capability'=%s",(CAPABILITY,))
        assert cur.fetchone()==(1,)
        cur.execute('SELECT reserved,observed FROM guild.mc_delegation_reservations')
        reserved,observed=cur.fetchone();assert reserved==1 and observed==0
    assert case.store._paid_invocation_refusal()=='paid_provider_unqualified'


def test_closed_gate_and_wrong_owner_do_not_dispatch(paid):
    case,authority,rid,enabled=paid
    with pytest.raises(Exception):authority.dispatch_once('mac-a',rid,1)
    with enabled(),pytest.raises(Exception):authority.dispatch_once('foreign',rid,1)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts');assert cur.fetchone()[0]==0


def test_scoped_stop_refuses_paid_receipt(paid):
    case,authority,rid,enabled=paid
    case.stop()
    with pytest.raises(Exception):dispatch(paid)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts');assert cur.fetchone()[0]==0


def test_claimed_generation_change_cannot_reopen_dispatched_receipt(paid):
    case,authority,rid,enabled=paid
    original=dispatch(paid)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('UPDATE guild.mc_delegations SET generation=2 WHERE request_id=%s',(rid,))
    with enabled(),pytest.raises(ActionContractError):authority.dispatch_once('mac-a',rid,2)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT operation_id,state FROM guild.mc_action_receipts')
        rows=cur.fetchall();assert [(str(r[0]),r[1]) for r in rows]==[(original.operation_id,'dispatched')]


@pytest.mark.parametrize('op',['prepare','claim','dispatch','finish','reconcile'])
@pytest.mark.parametrize('capability',[CAPABILITY,'fakework.sink_post'])
def test_generic_worker_cannot_mutate_paid_receipt_even_with_substituted_request(paid,op,capability):
    case,authority,rid,enabled=paid
    original=dispatch(paid)
    def snapshot():
        with case.connect() as conn,conn.cursor() as cur:
            cur.execute('SELECT row_to_json(r) FROM guild.mc_action_receipts r WHERE operation_id=%s',(original.operation_id,))
            return cur.fetchone()[0]
    before=snapshot()
    request={'op':op,'key':'api-call-1','grant_id':str(uuid4()),
        'request':{'operation':capability,'operation_version':1,'arguments':{}}}
    if op in ('dispatch','finish'):
        request['lease']={'receipt_generation':1,'token':'a'*43,'mode':'execute'}
    if op=='finish':request.update(state='verified',evidence={'kind':'forged','outcome':'success'})
    result=case.store.effect('mac-a',rid,1,request)
    assert result['code']=='paid_broker_required'
    assert snapshot()==before


def test_two_brokers_one_dispatch_commit(paid):
    from concurrent.futures import ThreadPoolExecutor
    def attempt():
        try:return dispatch(paid).operation_id
        except ActionContractError:return 'refused'
    with ThreadPoolExecutor(2) as pool:
        result=list(pool.map(lambda _:attempt(),range(2)))
    assert result.count('refused')==1


@pytest.mark.parametrize('change',['allocation','request','qualification','epoch'])
def test_durable_binding_change_refuses_without_receipt(paid,monkeypatch,change):
    case,authority,rid,enabled=paid
    if change=='qualification':
        monkeypatch.delattr(case.store,'_paid_profile_refusal')
    elif change=='epoch':
        from core.minimoi_actions.installation import InstallationAuthority,EpochPin
        with case.connect() as conn:
            InstallationAuthority().rotate(conn,case.pin,EpochPin(case.pin.installation,'dev',str(uuid4())))
    else:
        with case.connect() as conn,conn.cursor() as cur:
            if change=='allocation':
                cur.execute("UPDATE guild.mc_delegations SET reservation=reservation || '{\"reserved\":0.1}'::jsonb WHERE request_id=%s",(rid,))
            else:
                cur.execute("UPDATE guild.mc_delegations SET brief='unapproved replacement' WHERE request_id=%s",(rid,))
    with pytest.raises((ActionContractError,ValueError)):dispatch(paid)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts');assert cur.fetchone()[0]==0


@pytest.mark.parametrize('field',['expires_at','approval_expires_at'])
def test_qualification_wait_rechecks_paid_grant_and_approval_clock(paid,monkeypatch,field):
    import time
    from core.minimoi_actions.grants import _decode
    case,authority,rid,enabled=paid
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT g.grant_id,g.definition,clock_timestamp() FROM guild.mc_action_grants g JOIN guild.mc_delegations d ON d.grant_id=g.grant_id WHERE d.request_id=%s',(rid,))
        gid,definition,now=cur.fetchone()
        changed=replace(_decode(definition),**{field:now+timedelta(seconds=.4)})
        cur.execute('UPDATE guild.mc_action_grants SET definition=%s::jsonb,definition_digest=%s,expires_at=%s WHERE grant_id=%s',
            (changed.encoded,changed.digest,changed.expires_at,gid))
    original=case.store._paid_profile_refusal;calls=0
    def delayed(cur,fingerprint,now):
        nonlocal calls
        calls+=1
        # Initial binding, paid issuance, then paid preparation's _check.
        if calls==3:time.sleep(.6)
        return original(cur,fingerprint,now)
    monkeypatch.setattr(case.store,'_paid_profile_refusal',delayed)
    with pytest.raises(ActionContractError,match='grant_(expired|approval_expired)'):dispatch(paid)
    assert calls==3
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT count(*) FROM guild.mc_action_receipts');assert cur.fetchone()[0]==0


def test_expired_permit_after_transaction_exit_wait_never_returns(paid,monkeypatch):
    import time
    case,authority,rid,enabled=paid
    original=case.scope.transaction_checks
    @contextmanager
    def delayed(conn):
        with original(conn):
            yield
            time.sleep(.3)
    monkeypatch.setattr(case.scope,'transaction_checks',delayed)
    monkeypatch.setattr(case.store._receipts,'lease_until',lambda *args:datetime.now(timezone.utc)+timedelta(seconds=.1))
    with pytest.raises(ActionContractError,match='permit_expired'):dispatch(paid)
    with case.connect() as conn,conn.cursor() as cur:
        cur.execute('SELECT state FROM guild.mc_action_receipts');assert cur.fetchone()==('dispatched',)
        cur.execute('SELECT reserved FROM guild.mc_delegation_reservations');assert cur.fetchone()[0]==1
    # Commit happened: a later caller cannot reconstruct send permission.
    with pytest.raises(ActionContractError):dispatch(paid)
