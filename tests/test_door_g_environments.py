"""Part G of the door: staging is a real environment name. Mixed names are refused."""
from dataclasses import replace

import pytest

from core import names
from core.domain_api.auth import Authenticator
from core.domain_api.contract import (
    DomainError, KeyProfile, SIGNED_REQUEST_ENVIRONMENTS, require_signed_environment,
)
from core.domain_api.protocol import request_headers
from core.mc_tools.binding import MC_TOOLS_ENVIRONMENTS, served_environment
from core.mc_tools.service import ToolService
from domains.guild.board_operations import BOARD_ENVIRONMENTS, RECEIPT, board_environment
from minimoi_portal.guild_ui.board_actions import BoardActions, BoardRefused

CAP = 'german.phrases.create'
NOW = 1800000000
ROUTE = '/internal/domain-api/v1/german/woerter/phrases'
OP = '12345678-1234-4234-8234-123456789abc'
RAW = b'{"german":"Hallo"}'


def profile(**kwargs):
    params = dict(key_id='cos-german-dev', principal='robert', actor='cos', environment='dev',
                  domain='german', capabilities=frozenset({CAP}), secret=b'k' * 32, numeric_user_id=7)
    params.update(kwargs)
    return KeyProfile(**params)


def test_receivers_list_staging_explicitly_and_apart_from_the_names_list():
    listed = names.environments()
    assert 'staging' in listed
    for served in (SIGNED_REQUEST_ENVIRONMENTS, MC_TOOLS_ENVIRONMENTS, BOARD_ENVIRONMENTS):
        assert served <= listed
        assert served is not listed


def test_listed_name_refused_when_this_receiver_does_not_serve_it(monkeypatch):
    monkeypatch.setattr(
        'core.domain_api.contract.SIGNED_REQUEST_ENVIRONMENTS', frozenset({'dev', 'prod'}))
    with pytest.raises(DomainError, match='key_profile_invalid'):
        require_signed_environment('staging')


def test_staging_refused_when_dropped_from_the_names_list(monkeypatch):
    monkeypatch.setattr(names, 'environments', lambda: frozenset({'dev', 'prod'}))
    with pytest.raises(DomainError, match='key_profile_invalid'):
        require_signed_environment('staging')


def test_production_is_not_silently_prod_and_lab_is_refused():
    with pytest.raises(DomainError, match='key_profile_invalid'):
        profile(environment='production')
    assert not served_environment('production')
    assert not board_environment('production')
    assert not served_environment('lab')
    assert not board_environment('lab')


def test_staging_key_on_staging_receiver_is_admitted():
    staging = profile(environment='staging', key_id='cos-german-staging')
    auth = Authenticator(lambda _: staging, domain='german', environment='staging', clock=lambda: NOW)
    headers = request_headers(staging, method='POST', route=ROUTE, raw=RAW, operation=OP, now=NOW)
    context = auth.verify(method='POST', route=ROUTE, raw=RAW, headers=headers, capability=CAP)
    assert context.profile.environment == 'staging'


@pytest.mark.parametrize('key_env, receiver_env', [
    ('dev', 'staging'), ('staging', 'dev'), ('prod', 'staging'), ('staging', 'prod'),
])
def test_mixed_environments_are_refused(key_env, receiver_env):
    key = profile(environment=key_env, key_id='k-' + key_env)
    auth = Authenticator(lambda _: key, domain='german', environment=receiver_env, clock=lambda: NOW)
    headers = request_headers(key, method='POST', route=ROUTE, raw=RAW, operation=OP, now=NOW)
    with pytest.raises(DomainError, match='scope_denied'):
        auth.verify(method='POST', route=ROUTE, raw=RAW, headers=headers, capability=CAP)


def test_receiver_refuses_an_unlisted_environment():
    with pytest.raises(DomainError, match='installation_scope_invalid'):
        Authenticator(lambda _: None, domain='german', environment='lab')


def test_mc_tools_and_board_accept_staging_and_refuse_lab():
    ToolService(lambda: None, principal='owner', environment='staging')
    with pytest.raises(ValueError, match='tool_service_config_invalid'):
        ToolService(lambda: None, principal='owner', environment='lab')
    BoardActions(None, owner='robert', environment='staging', cursor_key=b'x' * 32)
    with pytest.raises(BoardRefused, match='board_configuration_invalid'):
        BoardActions(None, owner='robert', environment='lab', cursor_key=b'x' * 32)


def test_board_receipt_shape_names_staging():
    assert RECEIPT['properties']['environment']['enum'] == ['dev', 'staging', 'prod']


def test_live_revalidate_refuses_a_key_moved_from_staging_to_dev():
    staging = profile(environment='staging', key_id='cos-german-staging')
    current = [staging]
    auth = Authenticator(lambda _: current[0], domain='german', environment='staging', clock=lambda: NOW)
    headers = request_headers(staging, method='POST', route=ROUTE, raw=RAW, operation=OP, now=NOW)
    context = auth.verify(method='POST', route=ROUTE, raw=RAW, headers=headers, capability=CAP)
    current[0] = replace(staging, environment='dev')
    with pytest.raises(DomainError, match='scope_denied'):
        auth.revalidate(context, capability=CAP)
