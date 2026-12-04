"""Actual enrolled DB authority with a synthetic HTTP peer, never LiteLLM/provider.

Only this disposable fixture imports synthetic qualification and bypasses the
still-closed invocation activation gate. It proves client/ledger composition,
not the real gateway's upstream request count or provider pricing qualification.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from types import MappingProxyType

import pytest

from tests.partnership.test_enrolled_harness_postgres import schema,case
from tests.partnership.test_harness_port_postgres import card
from tests.agent_provider_broker.gateway_fixture import gateway
from tests.agent_provider_broker.test_completion_postgres import totals,expire_receipt
from core.canonical_json import canonical_bytes
from core.mc_delegation_dispatcher.paid_invocation import CAPABILITY,SCHEMA
from core.mc_delegation_dispatcher.store import Route,PAID_FALLBACK_ROUTE
from core.mc_delegation_dispatcher.scoped_execution import assignment_ref
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import GrantStore,CapabilityRule
from core.minimoi_actions.qualification import QualificationStore
from services.agent_provider_broker.broker import Broker
from services.agent_provider_broker.qualification import QUALIFIED_PROFILE,runtime_digest


@pytest.fixture
def installed(case,monkeypatch,tmp_path):
    with gateway() as peer:
        evidence=b'SYNTHETIC client peer only; not LiteLLM or real-provider qualification'
        p=replace(peer.profile,evidence_sha256=hashlib.sha256(evidence).hexdigest())
        peer.profile=p
        with case.connect() as conn,conn.cursor() as cur:
            cur.execute('TRUNCATE guild.mc_action_events,guild.mc_action_receipts CASCADE')
            cur.execute(Path('core/minimoi_actions/sql/009_observed_qualification.sql').read_text())
            cur.execute('TRUNCATE guild.mc_observed_qualifications')
        doc=card();doc['briefs']['build']=canonical_bytes({'schema':SCHEMA,'profile_digest':p.fingerprint,
            'request':{'model':p.model,'max_tokens':64,'messages':[{'role':'user','content':'Synthetic test only'}]}}).decode()
        doc['workers']['builder'].update(route=PAID_FALLBACK_ROUTE,amount='1')
        case.store.authority=replace(case.store.authority,launch_closure='verified',routes=MappingProxyType({
            PAID_FALLBACK_ROUTE:Route('usd',('fakework',),Decimal('2'),Decimal('10'),False)}))
        case.store._grants=GrantStore({**case.store._grants._catalogue,CAPABILITY:CapabilityRule(1,True,False)})
        case.scope.activate(case.connect);case.request(doc=doc)
        assert case.send()=='acknowledged'
        task=case.svc.get('task',case.tid,'tok-principal')
        with case.connect() as conn,conn.cursor() as cur:
            subject=case.scope.enrollments.authenticate(conn,case.pin,case.worker.token,
                principal=case.store.principal,task_id=case.tid,role='executor',
                assignment_ref=assignment_ref(task,'holder',case.seat),policy_version='policy')
            cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
            QualificationStore().record(conn,case.pin,subject,profile=QUALIFIED_PROFILE,
                runtime_digest=runtime_digest(p),observer='independent-fixture-observer',
                evidence_ref='retained:synthetic-client-only',evidence=evidence,observed_at=now,
                expires_at=p.expires_at+timedelta(seconds=1))
            cur.execute('SELECT request_id FROM guild.mc_delegations WHERE card_id=%s',(doc['card_id'],))
            rid=str(cur.fetchone()[0])
            cur.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Chicago')::date")
            day=cur.fetchone()[0]
            res={'requested':1,'reserved':1,'unit':'usd','day':day.isoformat()}
            cur.execute("UPDATE guild.mc_delegations SET state='claimed',runner_id='mac-a',generation=1,lease_until=clock_timestamp()+interval '60 seconds',reservation=%s::jsonb WHERE request_id=%s",(json.dumps(res),rid))
            cur.execute("INSERT INTO guild.mc_delegation_reservations(environment,route,day,unit,reserved,cap) VALUES('dev',%s,%s,'usd',1,10)",(PAID_FALLBACK_ROUTE,day))
        active=ContextVar('synthetic_gateway_test',default=False)
        monkeypatch.setattr(case.store,'_paid_invocation_refusal',lambda:None if active.get() else 'paid_provider_unqualified')
        monkeypatch.setattr(case.store,'_paid_profile_refusal',lambda cur,fp,now:None if active.get() and fp==p.fingerprint else 'unqualified',raising=False)
        @contextmanager
        def enabled():
            token=active.set(True)
            try:yield
            finally:active.reset(token)
        key=tmp_path.resolve()/'key';key.write_text('sk-synthetic-not-a-real-key');key.chmod(0o600)
        broker=Broker(case.store,p,key_file=key)
        yield case,broker,rid,enabled,peer


def test_real_db_qualified_client_once_then_receipt_accounting(installed):
    c,b,rid,enabled,peer=installed
    with enabled():assert b.run_once('mac-a',rid,1)['state']=='pending_receipt'
    assert len(peer.requests)==1 and totals(c)[:2]==(1,0)
    expire_receipt(c)
    assert b.completion.reconcile(rid)['state']=='settled'
    assert b.completion.complete(rid)['state']=='accepted'
    assert totals(c)[:2]==(0,Decimal('.0001'))
    with enabled(),pytest.raises((ActionContractError,ValueError)):b.run_once('mac-a',rid,1)
    assert len(peer.requests)==1


@pytest.mark.parametrize('change',['closed_gate','revoked','evidence','runtime','expired','stop','old_schema'])
def test_unqualified_never_reads_key_or_opens_connection(installed,change):
    c,b,rid,enabled,peer=installed
    b.key_file='/must-not-be-read'
    if change=='stop':c.stop()
    elif change!='closed_gate':
        with c.connect() as conn,conn.cursor() as cur:
            if change=='revoked':
                QualificationStore().revoke(conn,c.pin,b.profile.qualification_ref)
            elif change=='evidence':cur.execute("UPDATE guild.mc_observed_qualifications SET evidence_sha256=%s",('0'*64,))
            elif change=='runtime':cur.execute("UPDATE guild.mc_observed_qualifications SET runtime_digest=%s",('0'*64,))
            elif change=='old_schema':cur.execute("UPDATE guild.mc_observed_qualifications SET profile='paid.gateway.standard-text.v1'")
            else:
                cur.execute("UPDATE guild.mc_observed_qualifications SET observed_at=clock_timestamp()-interval '2 minutes',expires_at=clock_timestamp()-interval '1 minute'")
    with pytest.raises((ActionContractError,ValueError)) as error:
        if change=='closed_gate':b.run_once('mac-a',rid,1)
        else:
            with enabled():b.run_once('mac-a',rid,1)
    assert 'credential_unavailable' not in str(error.value)
    assert not peer.requests and totals(c)[:2]==(1,0)


def test_ambiguous_response_commits_no_resend_and_keeps_full_exposure(installed,monkeypatch):
    from services.agent_provider_broker.gateway_transport import PreparedConnection,TransportUnknown
    c,b,rid,enabled,peer=installed
    original=PreparedConnection.exchange
    def lost_response(self,permit):
        original(self,permit)
        raise TransportUnknown('synthetic lost acknowledgement')
    monkeypatch.setattr(PreparedConnection,'exchange',lost_response)
    with enabled():b.run_once('mac-a',rid,1)
    assert len(peer.requests)==1 and totals(c)[:2]==(1,0)
    assert totals(c)[2]['items'][0]['item_id']==rid
    with enabled(),pytest.raises((ActionContractError,ValueError)):b.run_once('mac-a',rid,1)
    assert len(peer.requests)==1


def test_gateway_profile_rejects_unbound_raw_worker_observation(installed):
    c,b,rid,enabled,peer=installed
    with enabled():b.run_once('mac-a',rid,1)
    from tests.agent_provider_broker.gateway_fixture import response
    with pytest.raises(ActionContractError,match='transport_required'):
        b.completion.record_response(rid,response(b.profile))
    assert totals(c)[:2]==(1,0)


def test_gateway_wire_request_digest_must_match_original_approved_translation(installed,monkeypatch):
    from services.agent_provider_broker.gateway_transport import PreparedConnection
    c,b,rid,enabled,peer=installed
    original=PreparedConnection.exchange
    def wrong_wire(self,permit):return replace(original(self,permit),wire_digest='0'*64)
    monkeypatch.setattr(PreparedConnection,'exchange',wrong_wire)
    with enabled(),pytest.raises(ActionContractError,match='transport_required'):
        b.run_once('mac-a',rid,1)
    assert len(peer.requests)==1 and totals(c)[:2]==(1,0)
