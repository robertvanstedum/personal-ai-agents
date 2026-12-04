"""Pure wire/guard tests; not pinned LiteLLM or provider qualification."""
import asyncio
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace, ModuleType
import sys
import time

import httpx
import pytest

from services.model_gateway import paid_once_guard as g


@pytest.fixture
def setup(monkeypatch):
    p = g.Policy('1'*64, '2'*64, '3'*64, '4'*64,
                 hashlib.sha256(Path(g.__file__).read_bytes()).hexdigest())
    p = replace(p, config_digest=p.measured_config())
    guard = g.PaidOnceGuard(p)
    checks = []
    monkeypatch.setattr(guard, '_check_runtime', lambda: checks.append(True))
    monkeypatch.setattr(guard, '_selected_paid', lambda kwargs: kwargs.get('model_info',{}).get('id')=='paid-id')
    constants = ModuleType('litellm.constants')
    constants.RETURN_RAW_MODEL_NAME_METADATA_KEY = 'fixture_return_raw_model'
    monkeypatch.setitem(sys.modules, 'litellm.constants', constants)
    auth = SimpleNamespace(api_key=p.key_digest, models=[g.ROUTE],
                           allowed_routes=['/v1/messages'], request_route='/v1/messages')
    body = {'model': g.ROUTE, 'max_tokens': 64, 'messages': [{'role':'user','content':'test'}], **g.OPTIONS}
    headers = {'anthropic-version':'2023-06-01',
        **{'x-minimoi-paid-'+k:v for k,v in
           [('operation','op-fixture'),('profile','a'*64),('request','b'*64),('config',p.config_digest)]}}
    data = {**body, 'proxy_server_request': {'method':'POST','url':'http://gateway/v1/messages',
                'headers':headers, 'body':{**body,'litellm_metadata':{'headers':headers}}, 'credential_fields':[]}}
    yield guard,auth,data,checks
    g._state.set(None)


def prepare(guard, auth, data):
    async def run():
        await guard.async_pre_call_hook(auth,None,data,'anthropic_messages')
        kwargs = await guard.async_pre_call_deployment_hook({'model':'anthropic/'+g.MODEL,'model_info':{'id':'paid-id'}},'anthropic_messages')
        return kwargs['client'],g._state.get()
    # Keep context in caller; asyncio.run's context is separately scoped.
    async def copied():
        result = await run()
        return result,copy_context()
    return asyncio.run(copied())


@pytest.fixture
def wire(monkeypatch):
    calls = []
    closed = []
    mode = {'status':200}
    class Stream:
        async def __aenter__(self):
            return self
        async def __aexit__(self,*args):pass
        @property
        def status_code(self):return mode['status']
        @property
        def headers(self):
            values={'content-type':'application/json','request-id':'req-fixture'}
            if mode.get('encoding'):values['content-encoding']=mode['encoding']
            if mode.get('no_id'):values.pop('request-id')
            return httpx.Headers(values)
        request = httpx.Request('POST','https://api.anthropic.com/v1/messages')
        async def aiter_raw(self):
            if mode.get('drop'):raise httpx.ReadError('synthetic')
            if mode.get('slow'):await asyncio.sleep(1)
            if mode.get('cancel'):raise asyncio.CancelledError()
            if mode.get('oversized'):
                yield b'x'*(g.MAX_RESPONSE+1)
                return
            yield b'{"fixture":true}'
    class Client:
        def __init__(self,**kw):
            assert kw['follow_redirects'] is False and kw['trust_env'] is False
            assert 0 < kw['timeout'] <= 25
        async def __aenter__(self):
            if mode.get('slow_enter'):await asyncio.sleep(1)
            return self
        async def __aexit__(self,*args):closed.append(True)
        def stream(self,method,url,**kw):
            calls.append((method,url,kw));return Stream()
    class Transport:
        def __init__(self,**kw):assert kw=={'retries':0}
    monkeypatch.setattr(httpx,'AsyncClient',Client)
    monkeypatch.setattr(httpx,'AsyncHTTPTransport',Transport)
    return calls,closed,mode


def send(client,state,context,body=None):
    body=dict(state.native_body) if body is None else body
    body.pop('service_tier',None)
    return context.run(asyncio.run, client.post(state.policy.upstream,
        headers={'anthropic-version':'2023-06-01','x-api-key':'synthetic'},data=json.dumps(body)))


def test_one_shot_repairs_only_verified_dropped_tier(setup,wire):
    guard,auth,data,checks=setup
    (client,state),context=prepare(guard,auth,data)
    result=send(client,state,context)
    assert result.status_code==200 and state.response_id=='req-fixture'
    assert json.loads(wire[0][0][2]['content'])==state.native_body
    assert len(wire[0])==len(wire[1])==1 and len(checks)==3
    assert wire[0][0][2]['headers']['Accept-Encoding']=='identity'
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(wire[0])==1


@pytest.mark.parametrize('field',['thinking','inference_geo','output_config','max_tokens','messages'])
def test_any_other_transform_change_refuses_before_send(setup,wire,field):
    (client,state),context=prepare(*setup[:3]);body=dict(state.native_body);body.pop(field)
    with pytest.raises(g.GuardRefused):send(client,state,context,body)
    assert not wire[0]


@pytest.mark.parametrize('status',[302,429,500,529])
def test_error_does_not_enable_vendor_or_router_retry(setup,wire,status):
    guard,auth,data,_=setup
    (client,state),context=prepare(guard,auth,data);wire[2]['status']=status
    assert send(client,state,context).status_code==status
    with pytest.raises(g.GuardRefused):send(client,state,context)
    with pytest.raises(g.GuardRefused):context.run(asyncio.run,
        guard.async_pre_call_deployment_hook({'model':'anthropic/'+g.MODEL},'anthropic_messages'))
    assert len(wire[0])==len(wire[1])==1


def test_lost_response_retains_attempt_and_closes(setup,wire):
    (client,state),context=prepare(*setup[:3]);wire[2]['drop']=True
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert state.attempted and len(wire[0])==len(wire[1])==1
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(wire[0])==1


def test_context_propagates_to_executor_thread_and_flag_is_shared(setup,wire):
    (client,state),context=prepare(*setup[:3])
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(send,client,state,context).result().status_code==200
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(wire[0])==1


def test_expired_deadline_and_wrong_context_send_nothing(setup,wire):
    (client,state),context=prepare(*setup[:3])
    with pytest.raises(g.GuardRefused):send(client,state,copy_context())
    state.deadline=time.monotonic()-1
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert not wire[0]


@pytest.mark.parametrize('change',[{'api_key':'0'*64},{'models':['*']},
    {'allowed_routes':['llm_api_routes']},{'request_route':'/anthropic/v1/messages'}])
def test_key_policy_must_be_exact(setup,change):
    guard,auth,data,_=setup
    for k,v in change.items():setattr(auth,k,v)
    with pytest.raises(g.GuardRefused):asyncio.run(guard.async_pre_call_hook(auth,None,data,'anthropic_messages'))


def test_dedicated_key_cannot_select_another_model(setup):
    guard,auth,data,_=setup;data['model']='other'
    with pytest.raises(g.GuardRefused):asyncio.run(guard.async_pre_call_hook(auth,None,data,'anthropic_messages'))


def test_normal_route_unchanged_and_stale_context_cleared(setup):
    guard,auth,data,_=setup
    auth.api_key='other';data={'model':'ordinary','messages':[]};before=dict(data)
    async def run():
        g._state.set(object())
        assert await guard.async_pre_call_hook(auth,None,data,'completion') is None
        assert g._state.get() is None
        assert await guard.async_pre_call_deployment_hook({'model':'ordinary'},'completion') is None
    asyncio.run(run());assert data==before


def test_disabled_default_rejects_paid_route(setup):
    _,auth,data,_=setup
    with pytest.raises(g.GuardRefused):asyncio.run(g.paid_once_guard.async_pre_call_hook(auth,None,data,'anthropic_messages'))


def test_selecting_paid_deployment_by_id_cannot_bypass_pre_hook(setup):
    guard=setup[0]
    with pytest.raises(g.GuardRefused):asyncio.run(guard.async_pre_call_deployment_hook(
        {'model':'anthropic/'+g.MODEL,'model_info':{'id':'paid-id'}},'anthropic_messages'))


@pytest.mark.parametrize('extra',[{'tools':[]},{'api_base':'http://attacker'},
    {'extra_body':{}},{'mock_response':'forged'},{'service_tier':'auto'}])
def test_unsupported_request_options_are_refused(setup,extra):
    guard,auth,data,_=setup;data['proxy_server_request']['body'].update(extra)
    with pytest.raises(g.GuardRefused):asyncio.run(guard.async_pre_call_hook(auth,None,data,'anthropic_messages'))


def test_guard_bytes_and_schema_are_part_of_config_identity(setup):
    p=setup[0].policy
    assert p.measured_config()!=replace(p,guard_digest='0'*64).measured_config()
    assert p.measured_config()!=replace(p,key_digest='0'*64).measured_config()


def test_duplicate_json_is_not_accepted():
    with pytest.raises(g.GuardRefused):g.strict_json('{"a":1,"a":2}')


def test_conflicting_native_tier_is_not_repaired(setup,wire):
    (client,state),context=prepare(*setup[:3]);body={**state.native_body,'service_tier':'auto'}
    with pytest.raises(g.GuardRefused):context.run(asyncio.run,client.post(state.policy.upstream,
        headers={'anthropic-version':'2023-06-01'},data=json.dumps(body)))
    assert not wire[0]


@pytest.mark.parametrize('encoding_header',['accept-encoding','Accept-Encoding','ACCEPT-ENCODING'])
def test_encoding_is_identity_regardless_of_vendor_default_case(setup,wire,encoding_header):
    (client,state),context=prepare(*setup[:3])
    context.run(asyncio.run,client.post(state.policy.upstream,
        headers={'anthropic-version':'2023-06-01',encoding_header:'gzip, br'},data=json.dumps(state.native_body)))
    observed=wire[0][0][2]['headers']
    assert [(k,v) for k,v in observed.items() if k.lower()=='accept-encoding']==[('Accept-Encoding','identity')]


@pytest.mark.parametrize('mode',['oversized','encoding','slow','cancel'])
def test_response_failure_keeps_irreversible_attempt_and_closes(setup,wire,mode):
    (client,state),context=prepare(*setup[:3])
    wire[2][mode]='gzip' if mode=='encoding' else True
    if mode=='slow':state.deadline=time.monotonic()+.02
    error=asyncio.CancelledError if mode=='cancel' else g.GuardRefused
    with pytest.raises(error):send(client,state,context)
    assert state.attempted and len(wire[0])==len(wire[1])==1
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(wire[0])==1


def test_final_runtime_check_cannot_extend_original_deadline(setup,wire,monkeypatch):
    guard=setup[0];(client,state),context=prepare(*setup[:3])
    state.deadline=time.monotonic()+.01
    monkeypatch.setattr(guard,'_check_runtime',lambda:time.sleep(.03))
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert not wire[0]


def test_timeout_while_opening_client_cannot_transmit_late(setup,wire):
    (client,state),context=prepare(*setup[:3]);wire[2]['slow_enter']=True
    state.deadline=time.monotonic()+.02
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert state.attempted and not wire[0]


def test_config_drift_between_deployment_and_http_is_refused(setup,wire,monkeypatch):
    guard=setup[0];(client,state),context=prepare(*setup[:3])
    def changed():raise g.GuardRefused()
    monkeypatch.setattr(guard,'_check_runtime',changed)
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert not wire[0]


def test_two_contexts_in_parallel_share_one_attempt_flag(setup,wire):
    (client,state),context=prepare(*setup[:3])
    contexts=[context.copy(),context.copy()]
    def try_send(ctx):
        try:send(client,state,ctx);return 'sent'
        except g.GuardRefused:return 'refused'
    with ThreadPoolExecutor(2) as pool:out=list(pool.map(try_send,contexts))
    assert sorted(out)==['refused','sent'] and len(wire[0])==1


def test_independent_requests_do_not_share_attempt_state(setup,wire):
    first,ctx1=prepare(*setup[:3]);second,ctx2=prepare(*setup[:3])
    assert first[1] is not second[1]
    send(*first,ctx1);send(*second,ctx2)
    assert len(wire[0])==2


@pytest.mark.parametrize('route',['/v1/messages/count_tokens','/v1/messages/','/key/info','/anthropic/v1/messages'])
def test_descendant_or_management_routes_are_refused_exactly(setup,route):
    guard,auth,data,_=setup;auth.request_route=route
    data['proxy_server_request']['url']='http://gateway'+route
    with pytest.raises(g.GuardRefused):asyncio.run(guard.async_pre_call_hook(auth,None,data,'anthropic_messages'))


def test_alternate_selected_deployment_cannot_reuse_paid_context(setup):
    guard,auth,data,_=setup
    async def run():
        await guard.async_pre_call_hook(auth,None,data,'anthropic_messages')
        with pytest.raises(g.GuardRefused):await guard.async_pre_call_deployment_hook(
            {'model':'anthropic/'+g.MODEL,'model_info':{'id':'unrelated-id'}},'anthropic_messages')
    asyncio.run(run())


def test_missing_provider_identity_is_not_synthesized(setup,wire):
    guard,auth,data,_=setup;(client,state),context=prepare(guard,auth,data);wire[2]['no_id']=True
    send(client,state,context)
    assert state.response_id is None
    with pytest.raises(g.GuardRefused):context.run(asyncio.run,
        guard.async_post_call_response_headers_hook(data,auth,{}))


def test_runtime_projection_redacts_key_and_detects_drift():
    row={'model_name':g.ROUTE,'litellm_params':{'model':'anthropic/'+g.MODEL,'api_key':'private-fixture'},
         'model_info':{'id':'paid-id'}}
    router=SimpleNamespace(get_model_list=lambda **_: [row],num_retries=0,cache_responses=False)
    projection=g.runtime_projection(router,[])
    assert b'private-fixture' not in g.encoded(projection)
    before=g.fingerprint(projection);router.fallbacks=[{g.ROUTE:['unrelated']}]
    assert g.fingerprint(g.runtime_projection(router,[]))!=before
    router.num_retries=1
    with pytest.raises(g.GuardRefused):g.runtime_projection(router,[])


def test_actual_runtime_checker_refuses_changed_observation(setup,monkeypatch):
    guard=setup[0]
    row={'model_name':g.ROUTE,'litellm_params':{'model':'anthropic/'+g.MODEL,'api_key':'private-fixture'},
         'model_info':{'id':'paid-id'}}
    router=SimpleNamespace(get_model_list=lambda **_: [row],num_retries=0,cache_responses=False)
    lite=ModuleType('litellm');lite.callbacks=[guard]
    server=ModuleType('litellm.proxy.proxy_server');server.llm_router=router
    monkeypatch.setitem(sys.modules,'litellm',lite)
    monkeypatch.setitem(sys.modules,'litellm.proxy.proxy_server',server)
    p=replace(guard.policy,runtime_digest=g.fingerprint(g.runtime_projection(router,[guard])))
    guard.policy=replace(p,config_digest=p.measured_config())
    g.PaidOnceGuard._check_runtime(guard)
    row['litellm_params']['timeout']=5
    with pytest.raises(g.GuardRefused):g.PaidOnceGuard._check_runtime(guard)
