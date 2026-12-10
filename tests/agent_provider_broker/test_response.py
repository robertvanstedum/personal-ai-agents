from dataclasses import replace
from decimal import Decimal, localcontext
import json

import pytest

from tests.agent_provider_broker.test_provider_broker_profile import profile
from services.agent_provider_broker.response import interpret, ResponseUnknown, MAX_RESPONSE_BYTES
from core.mc_delegation_dispatcher.paid_invocation import ledger_usd


def body():
    return {'id':'message_fixture','type':'message','role':'assistant','model':'test-model',
        'content':[{'type':'text','text':'answer'}],'stop_reason':'end_turn','stop_sequence':None,
        'usage':{'input_tokens':100,'output_tokens':5}}


def check(value):
    return interpret(profile(),json.dumps(value).encode(),request_max_tokens=10)


def test_exact_cost_independent_of_decimal_context():
    p=replace(profile(),input_usd_per_million='3.000000001')
    with localcontext() as ctx:
        ctx.prec=2
        result=interpret(p,json.dumps(body()).encode(),request_max_tokens=10)
    assert Decimal(result['amount'])==Decimal('.0003750000001')


def test_existing_ledger_quantum_rounds_up_independent_of_context():
    with localcontext() as ctx:
        ctx.prec=2
        assert ledger_usd(Decimal('.0000001'))==Decimal('.0001')
        assert ledger_usd(Decimal('.7500000002'))==Decimal('.7501')
        assert ledger_usd(Decimal('2'))==Decimal('2.0000')


@pytest.mark.parametrize('usage',[
    {'input_tokens':True,'output_tokens':5}, {'input_tokens':0,'output_tokens':5},
    {'input_tokens':100,'output_tokens':0}, {'input_tokens':100,'output_tokens':11},
    {'input_tokens':200001,'output_tokens':5}, {'input_tokens':100,'output_tokens':5.0},
    {'input_tokens':100,'output_tokens':5,'cache_creation_input_tokens':1},
    {'input_tokens':100,'output_tokens':5,'service_tier':'priority'},
])
def test_unknown_usage_is_not_zero(usage):
    value=body();value['usage']=usage
    with pytest.raises(ResponseUnknown):check(value)


@pytest.mark.parametrize('change',[
    {'model':'wrong'}, {'role':'user'}, {'stop_reason':None}, {'stop_reason':'tool_use'},
    {'content':[{'type':'tool_use','text':'x'}]}, {'content':[{'type':'text','text':''}]},
    {'content':[{'type':'text','text':'x'*131073}]}, {'unqualified':'extension'},
])
def test_incomplete_or_unqualified_response(change):
    value=body();value.update(change)
    with pytest.raises(ResponseUnknown):check(value)


@pytest.mark.parametrize('raw',[b'{',b'{"x":1,"x":2}',b'{"x":NaN}',b'\xff',b' '* (MAX_RESPONSE_BYTES+1)])
def test_bounded_strict_bytes(raw):
    with pytest.raises(ResponseUnknown):interpret(profile(),raw,request_max_tokens=10)
