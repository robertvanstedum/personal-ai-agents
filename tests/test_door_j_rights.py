"""The rights each tutor reads: granted once, withdrawn at once, never revived by a second run."""
import json
import os
import stat
import time

import pytest

from core.domain_api.admission import Admission, Caller, RightsStore
from core.domain_api.contract import DomainError
from core.domain_api.provision import (load_receiver_profiles, provision_tutor_keys, provision_tutor_rights,
                                       rights_path, withdraw_tutor_rights)
from scripts.domain_api import tutor_rights

WHERE = dict(environment='staging', installation='production')


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / 'keys'
    provision_tutor_keys(folder, principal='robert', numeric_user_id=7, **WHERE)
    return folder


def ask(root, actor='cos', domain='german', verb='save'):
    """The tutor's own decision for one signed caller."""
    key_id = f'{actor}-{domain}-staging'
    profile = load_receiver_profiles(root, domain=domain, allowed_actors={'cos', 'mc'}, **WHERE).lookup(key_id)
    caller = Caller('agent', actor, 'robert', 'production', 'staging', domain, 'signed_request', key_id,
                    profile.capabilities, time.time() + 60, False, 7)
    store = RightsStore(rights_path(root, domain=domain, **WHERE))
    return Admission(store).check(key_id, f'{domain}.tutor.{verb}', expected=caller,
                                  record_ok=lambda: True, live_turn=lambda: True)


def test_a_key_allows_nothing_until_its_rights_exist(root):
    with pytest.raises(DomainError, match='rights_unavailable'):
        ask(root)
    rows = provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    assert len(rows) == 4 and all(row['written'] for row in rows)
    for actor in ('cos', 'mc'):
        for domain in ('german', 'portuguese'):
            for verb in ('read', 'save', 'review', 'word'):
                ask(root, actor, domain, verb)
    for row in rows:
        assert stat.S_IMODE(os.stat(row['path']).st_mode) == 0o600
        assert 'secret' not in open(row['path']).read()


def test_a_second_grant_never_revives_a_withdrawn_right(root):
    provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    assert {row['state'] for row in withdraw_tutor_rights(root, **WHERE)} == {'withdrawn'}
    with pytest.raises(DomainError, match='right_withdrawn'):
        ask(root)
    assert not any(row['written'] for row in provision_tutor_rights(root, expires_at=time.time() + 900, **WHERE))
    with pytest.raises(DomainError, match='right_withdrawn'):
        ask(root)


def test_only_a_missing_rights_file_is_added_again(root):
    rows = provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    os.unlink(rows[2]['path'])
    again = provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    assert [row['written'] for row in again] == [False, False, True, False]


def test_one_damaged_file_does_not_stop_the_other_withdrawals(root):
    rows = provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    open(rows[0]['path'], 'w').write('{')
    states = [row['state'] for row in withdraw_tutor_rights(root, **WHERE)]
    assert states == ['unreadable', 'withdrawn', 'withdrawn', 'withdrawn']
    with pytest.raises(DomainError):
        ask(root, 'cos', 'german')


@pytest.mark.parametrize('expires_at', [0, -1, float('inf'), float('nan'), '600', True])
def test_an_unusable_expiry_writes_nothing(root, expires_at):
    with pytest.raises(DomainError, match='rights_expiry_invalid'):
        provision_tutor_rights(root, expires_at=expires_at, **WHERE)
    assert not (root / 'rights').exists()


def test_a_missing_key_writes_no_rights(root):
    (root / 'receivers/portuguese/production/staging/mc.json').unlink()
    with pytest.raises(DomainError, match='key_unavailable'):
        provision_tutor_rights(root, expires_at=time.time() + 600, **WHERE)
    assert not (root / 'rights').exists()


def test_the_script_grants_withdraws_and_refuses_production(root, capsys):
    base = ['--root', str(root)]
    for bad in (['grant', *base], ['grant', *base, '--days', '91'], ['grant', *base, '--days', '5', '--environment', 'prod'],
                ['withdraw', *base, '--environment', 'prod']):
        with pytest.raises(SystemExit) as stopped:
            tutor_rights.main(bad)
        assert isinstance(stopped.value.code, str)
    assert tutor_rights.main(['grant', *base, '--days', '5']) == 0
    assert tutor_rights.main(['withdraw', *base]) == 0
    said = capsys.readouterr().out
    assert said.count('granted') == 4 and said.count('withdrawn') == 4
    secret = json.loads((root / 'callers/cos/german.staging.json').read_text())['secret_hex']
    assert secret not in said
