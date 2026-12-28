"""The keys a tutor uses to ask a partner's host: one right, one host, separate folders."""
import json
import stat

import pytest

from core.domain_api.contract import DomainError
from core.domain_api.provision import (load_caller_profile, load_receiver_profiles, load_source_caller,
                                       load_source_host_keys, provision_source_keys, provision_tutor_keys,
                                       source_caller_path, source_host_path)
from core.domain_api.receiver import PARTNER_ACTORS
from scripts.domain_api import provision_tutor_keys as script

WHERE = dict(environment='staging', installation='production')
WHO = dict(principal='robert', numeric_user_id=7)


@pytest.fixture
def root(tmp_path):
    provision_tutor_keys(tmp_path / 'keys', **WHERE, **WHO)
    provision_source_keys(tmp_path / 'keys', **WHERE, **WHO)
    return tmp_path / 'keys'


def test_each_key_has_one_right_at_one_host(root):
    secrets = set()
    for domain in ('german', 'portuguese'):
        for seat in ('cos', 'mc'):
            mine = load_source_caller(root, domain=domain, seat=seat, **WHERE)
            assert (mine.actor, mine.domain, mine.capabilities) == (domain, domain, {domain + '.source.ask'})
            hosts = load_source_host_keys(root, seat=seat, **WHERE)
            assert hosts.lookup(mine.key_id) == mine
            other = load_source_host_keys(root, seat='mc' if seat == 'cos' else 'cos', **WHERE)
            assert other.lookup(mine.key_id) is None
            secrets.add(mine.secret)
            secrets.add(load_caller_profile(root, actor=seat, domain=domain, environment='staging').secret)
    assert len(secrets) == 8


def test_no_folder_holds_the_other_sides_keys(root):
    kept = {}
    for path in root.rglob('*.json'):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        kept.setdefault(path.relative_to(root).parts[0], set()).add(json.loads(path.read_text())['actor'])
    assert kept == {'callers': PARTNER_ACTORS, 'receivers': PARTNER_ACTORS,
                    'source-callers': {'german', 'portuguese'}, 'source-hosts': {'german', 'portuguese'}}
    assert PARTNER_ACTORS == {'cos', 'mc'}


def test_a_key_in_the_wrong_place_is_refused(root):
    mine = source_caller_path(root, domain='german', seat='cos', environment='staging')
    partner = root / 'callers/cos/german.staging.json'
    right, theirs = mine.read_text(), partner.read_text()
    mine.write_text(theirs)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_source_caller(root, domain='german', seat='cos', **WHERE)
    mine.write_text(source_caller_path(root, domain='german', seat='mc', environment='staging').read_text())
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_source_caller(root, domain='german', seat='cos', **WHERE)
    partner.write_text(right)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_caller_profile(root, actor='cos', domain='german', environment='staging')
    receiver = root / 'receivers/german/production/staging/cos.json'
    receiver.write_text(right)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_receiver_profiles(root, domain='german', allowed_actors={'cos'}, **WHERE)
    mine.write_text(right)
    mine.chmod(0o644)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_source_caller(root, domain='german', seat='cos', **WHERE)


def test_a_half_pair_is_completed_and_nothing_else_changes(root):
    with pytest.raises(DomainError, match='key_already_present'):
        provision_source_keys(root, **WHERE, **WHO)
    before = {path: path.read_bytes() for path in root.rglob('*.json')}
    lost = [source_caller_path(root, domain='german', seat='mc', environment='staging'),
            source_host_path(root, seat='cos', domain='portuguese', **WHERE)]
    for path in lost:
        path.unlink()
    provision_source_keys(root, **WHERE, **WHO)
    assert {path: path.read_bytes() for path in root.rglob('*.json')} == before


def test_an_unmatched_file_stops_everything(tmp_path):
    path = source_host_path(tmp_path, seat='mc', domain='portuguese', **WHERE)
    path.parent.mkdir(parents=True)
    path.write_text('{}')
    with pytest.raises(DomainError, match='key_already_present'):
        provision_source_keys(tmp_path, **WHERE, **WHO)
    assert [p for p in tmp_path.rglob('*.json')] == [path] and path.read_text() == '{}'
    with pytest.raises(DomainError, match='key_location_invalid'):
        provision_source_keys(tmp_path / 'data' / 'keys', **WHERE, **WHO)
    for bad in (dict(WHERE, environment='production'), dict(WHERE, installation='staging')):
        with pytest.raises(DomainError):
            provision_source_keys(tmp_path / 'other', **bad, **WHO)
    with pytest.raises(DomainError):
        provision_source_keys(tmp_path / 'other', **WHERE, principal='owner', numeric_user_id=7)
    assert not (tmp_path / 'other').exists()


def test_the_script_makes_them_without_showing_a_secret(tmp_path, capsys):
    base = ['--root', str(tmp_path / 'keys'), '--principal', 'robert', '--numeric-user-id', '7', '--source-keys']
    assert script.main(base) == 0
    said = capsys.readouterr().out
    assert said.count('-asks-') == 4 and not (tmp_path / 'keys/callers').exists()
    for path in (tmp_path / 'keys').rglob('*.json'):
        assert json.loads(path.read_text())['secret_hex'] not in said
        assert 'prod' not in path.parts and '.prod.' not in path.name        # only when it is spelled out
    assert script.main([*base, '--environment', 'prod']) == 0
