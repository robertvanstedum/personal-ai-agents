"""Pure route refusal tests; no provider or database calls."""
from dataclasses import replace
from decimal import Decimal
import json
from pathlib import Path
import sys
from types import MappingProxyType

sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from core.mc_delegation_dispatcher.store import Authority,Route,route_refusal,PAID_FALLBACK_ROUTE,Judgment


def authority():
    base=Authority.parse(json.loads((Path(__file__).parent/'authority.test_values.json').read_text()))
    route=Route('usd',('fakework',),Decimal(100),Decimal(10),False)
    return replace(base,launch_closure='verified',routes=MappingProxyType({PAID_FALLBACK_ROUTE:route}))


def test_only_one_fixed_usd_route_can_reach_other_admission_gates():
    a=authority()
    assert route_refusal(a,PAID_FALLBACK_ROUTE,'fakework') is None
    second=replace(a,routes=MappingProxyType({**a.routes,'second':a.routes[PAID_FALLBACK_ROUTE]}))
    assert route_refusal(second,PAID_FALLBACK_ROUTE,'fakework')['code']=='paid_route_configuration_conflict'
    assert route_refusal(second,'second','fakework')['code']=='paid_route_not_allowed'


def test_unverified_launch_stays_closed():
    a=replace(authority(),launch_closure='pending')
    assert route_refusal(a,PAID_FALLBACK_ROUTE,'fakework')['code']=='route_supervised_only'


def test_paid_production_route_refused():
    a=replace(authority(),environment='prod')
    assert route_refusal(a,PAID_FALLBACK_ROUTE,'fakework')['code']=='paid_route_not_allowed'


def test_paid_judgment_conflicts_with_shared_envelope():
    a=replace(authority(),judgment=Judgment('paidjudge','usd',10,Decimal(10),Decimal(1),2,2))
    assert route_refusal(a,PAID_FALLBACK_ROUTE,'fakework')['code']=='paid_route_configuration_conflict'


def test_fixed_paid_route_cannot_be_relabelled_notional_or_test_units():
    a=authority()
    for unit in ('usd_notional','test_units','minutes'):
        changed=replace(a,routes=MappingProxyType({PAID_FALLBACK_ROUTE:replace(a.routes[PAID_FALLBACK_ROUTE],unit=unit)}))
        assert route_refusal(changed,PAID_FALLBACK_ROUTE,'fakework')['code']=='paid_route_unit_required'
