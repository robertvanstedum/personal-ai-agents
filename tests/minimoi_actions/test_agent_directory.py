from dataclasses import replace
import pytest
from core.minimoi_actions.agent_directory import AgentDirectory, Card, InstalledRoute, IssuedSession
from core.minimoi_actions.context import ActionContractError


def card():
    return Card('Claude managed','anthropic','managed_session','local-rpc-v1','research-v1','host-a',
                ('agent_request','task'),('request.review','task.research'),('personal',))


def directory():
    c=card()
    return AgentDirectory((InstalledRoute(c.transport_ref,c.profile_ref,c.work_kinds,c.operations,
        (('agent_request','request.review'),('task','task.research'))),))


@pytest.mark.parametrize('change',[{'work_kinds':('chat',)}, {'operations':()}, {'execution_mode':'vendor'},
    {'transport_ref':'https://arbitrary'}, {'label':'hidden\nsecret'}, {'scopes':('personal','personal')}])
def test_cards_are_explicit_and_bounded(change):
    with pytest.raises(ActionContractError):replace(card(),**change)


def test_installed_support_not_vendor_allowlist():
    d=directory();d._supported(replace(card(),family='new-vendor'))
    with pytest.raises(ActionContractError,match='unsupported'):d._supported(replace(card(),transport_ref='missing'))


def test_private_issuance_repr_hides_token():
    assert 'secret-token' not in repr(IssuedSession(None,'secret-token',None))


def test_duplicate_route_configuration_refused():
    r=InstalledRoute('local','profile',('task',),('research',),(('task','research'),))
    with pytest.raises(ActionContractError):AgentDirectory((r,r))
