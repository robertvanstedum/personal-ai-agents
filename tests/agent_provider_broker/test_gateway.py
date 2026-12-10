from dataclasses import replace
from decimal import Decimal,localcontext
import json
import os

import pytest

from tests.agent_provider_broker.gateway_fixture import gateway,profile,permit,response
from services.agent_provider_broker.gateway_transport import PreparedConnection,TransportRefused,TransportUnknown,read_gateway_key
from services.agent_provider_broker.profile import ProfileRefused
from services.agent_provider_broker.response import interpret,ResponseUnknown

KEY='sk-synthetic-not-a-real-key'


@pytest.mark.parametrize('value',[True,104,106,'105',None,-1])
def test_derived_gateway_total_is_exact_and_not_a_price_input(value):
    p=profile();body=json.loads(response(p));body['usage']['total_tokens']=value
    with pytest.raises(ResponseUnknown):interpret(p,json.dumps(body).encode(),request_max_tokens=64)


def test_gateway_schema_revision_invalidates_old_profile():
    p=profile()
    assert p.gateway.response_schema=='minimoi.anthropic.standard-text.v2'
    with pytest.raises(ProfileRefused):replace(p.gateway,response_schema='minimoi.anthropic.standard-text.v1')


def test_one_request_fixed_route_and_no_environment_proxy(monkeypatch):
    monkeypatch.setenv('HTTP_PROXY','http://127.0.0.1:1')
    with gateway() as peer:
        p=peer.profile;connection=PreparedConnection(p,KEY).connect()
        original=permit(p)
        result=connection.exchange(original)
        with pytest.raises(TransportRefused):connection.exchange(original)
        assert result.operation_id==original.operation_id and len(peer.requests)==1
        headers,body=peer.requests[0]
        assert body['model']==p.gateway.route and body['thinking']=={'type':'disabled'}
        assert body['service_tier']=='standard_only' and body['stream'] is False
        assert body['inference_geo']=='global' and headers['anthropic-version']=='2023-06-01'
        assert KEY not in repr(result) and KEY not in repr(connection)


@pytest.mark.parametrize('mode',['redirect','429','500','drop','wrong_identity','chunked','compressed',
                                  'oversized','missing_length','duplicate','torn','slow'])
def test_ambiguous_response_never_retries_or_follows(mode):
    with gateway(mode) as peer:
        conn=PreparedConnection(peer.profile,KEY).connect()
        with pytest.raises(TransportUnknown,match='response_unknown'):
            conn.exchange(permit(peer.profile,ms=100 if mode=='slow' else 5000))
        assert len(peer.requests)==1


def test_expired_connection_deadline_sends_no_request():
    with gateway() as peer:
        conn=PreparedConnection(peer.profile,KEY).connect();conn.started-=31
        with pytest.raises(TransportUnknown):conn.exchange(permit(peer.profile))
        assert not peer.requests


def test_concurrent_use_of_one_connection_still_sends_once():
    from concurrent.futures import ThreadPoolExecutor
    with gateway() as peer:
        conn=PreparedConnection(peer.profile,KEY).connect();p=permit(peer.profile)
        def run(_):
            try:conn.exchange(p);return 'sent'
            except TransportRefused:return 'refused'
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(run,range(2)))
        assert sorted(results)==['refused','sent'] and len(peer.requests)==1


def test_full_context_upper_tier_and_actual_tier_costs():
    p=profile()
    with localcontext() as ctx:
        ctx.prec=2
        assert p.maximum_usd==Decimal('.510240')
        assert p.usage_usd(100000,10)==Decimal('.010005')
        assert p.usage_usd(100001,10)==Decimal('.0500255')
    normal=interpret(p,response(p),request_max_tokens=64)
    assert normal['amount']=='0.0000125' and normal['task_status']=='completed'


@pytest.mark.parametrize('changes',[{'stop_reason':'refusal','content':[]},
                                   {'stop_reason':'max_tokens'}, {'content':[]}])
def test_billed_usage_is_separate_from_task_success(changes):
    p=profile();result=interpret(p,response(p,**changes),request_max_tokens=64)
    assert result['task_status']=='failed' and Decimal(result['amount'])>0


@pytest.mark.parametrize('change',[{'cache_read_input_tokens':1},{'cache_creation_input_tokens':1},
    {'service_tier':'priority'},{'inference_geo':'us'},{'speed':'fast'},
    {'server_tool_use':{'web_fetch_requests':1,'web_search_requests':0}},
    {'output_tokens_details':{'thinking_tokens':1}}, {'unknown_billable_dimension':0}])
def test_unqualified_billing_dimensions_remain_unknown(change):
    p=profile();body=json.loads(response(p));body['usage'].update(change)
    with pytest.raises(ResponseUnknown):interpret(p,json.dumps(body).encode(),request_max_tokens=64)


def test_profile_fingerprint_covers_all_gateway_and_price_identity():
    p=profile()
    for field,value in [('image_digest','b'*64),('config_digest','c'*64),('key_policy_digest','d'*64),
                        ('transport_digest','e'*64),('port',12346),('low_input_usd_per_million','0.11')]:
        assert replace(p,gateway=replace(p.gateway,**{field:value})).fingerprint!=p.fingerprint
    with pytest.raises(ProfileRefused):replace(p,gateway=replace(p.gateway,address='169.254.169.254'))
    with pytest.raises(ProfileRefused):replace(p,gateway=replace(p.gateway,address='api.anthropic.com'))
    with pytest.raises(ProfileRefused):replace(p,maximum_input_tokens=100000)


def test_key_reader_rejects_permissions_links_and_symlinks(tmp_path):
    path=tmp_path.resolve()/'key';path.write_text(KEY);path.chmod(0o600)
    assert read_gateway_key(path)==KEY
    path.chmod(0o644)
    with pytest.raises(TransportRefused):read_gateway_key(path)
    path.chmod(0o600);link=path.parent/'hard';os.link(path,link)
    with pytest.raises(TransportRefused):read_gateway_key(path)
    link.unlink();link.symlink_to(path)
    with pytest.raises(TransportRefused):read_gateway_key(link)
