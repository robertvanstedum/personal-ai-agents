"""Part I-1 of the door: one caller description, one decision, one lock."""
import json
import threading
import time

import pytest

from core.domain_api.admission import (
    Admission, Caller, RightsStore, StoreLock, caller_from_verified, tutor_right,
)
from core.domain_api.contract import DomainError, KeyProfile, VerifiedRequest


NOW = 1800000000
CID = 'cos-german-staging'
READ = tutor_right('german', 'read')
SAVE = tutor_right('german', 'save')
REVIEW = tutor_right('german', 'review')


def caller(**kwargs):
    params = dict(kind='agent', seat='cos', principal='robert', installation='production',
                  environment='staging', domain='german', proved_by='signed_request',
                  credential_id=CID, rights=frozenset({READ, SAVE, REVIEW}),
                  expires_at=NOW + 30, withdrawn=False, numeric_user_id=7)
    params.update(kwargs)
    return Caller(**params)


def store_with(tmp_path, *callers):
    store = RightsStore(tmp_path)
    for item in callers:
        store.write(item)
    return store


def facts(item=None, **kwargs):
    params = dict(expected=item if item is not None else caller(), record_ok=True, live_turn=True)
    params.update(kwargs)
    return params


def test_reading_saving_and_review_are_separate_rights():
    word = tutor_right('german', 'word')
    assert READ != SAVE != REVIEW != word
    assert {READ, SAVE, REVIEW, word} == {
        'german.tutor.read', 'german.tutor.save', 'german.tutor.review', 'german.tutor.word',
    }
    with pytest.raises(DomainError, match='right_invalid'):
        tutor_right('guild', 'read')
    with pytest.raises(DomainError, match='right_invalid'):
        tutor_right('german', 'delete')


def test_both_partner_seats_may_hold_the_same_tutor_rights():
    for seat in ('cos', 'mc'):
        item = caller(seat=seat, credential_id=seat + '-german-staging')
        assert SAVE in item.rights and READ in item.rights and REVIEW in item.rights
        assert not item.carries_owner_authority()
    owner = caller(kind='person', seat='owner', credential_id='owner-german-staging')
    assert not owner.carries_owner_authority()


def test_withdrawal_before_the_change_refuses_and_shows_nothing(tmp_path):
    shown = []
    admission = Admission(store_with(tmp_path, caller()), clock=lambda: NOW)
    admission.withdraw(CID)
    with pytest.raises(DomainError, match='right_withdrawn'):
        admission.apply(CID, SAVE, lambda: shown.append('saved') or 'ok', **facts())
    assert shown == []


def test_withdrawal_while_waiting_for_the_lock(tmp_path):
    admission = Admission(store_with(tmp_path, caller()), clock=lambda: NOW)
    started, result = threading.Event(), []

    def hold():
        with admission._lock:
            started.set()
            time.sleep(0.05)
            admission.withdraw(CID)

    def waiter():
        started.wait(1)
        try:
            admission.check(CID, SAVE, **facts())
            result.append('yes')
        except DomainError as error:
            result.append(error.code)

    first = threading.Thread(target=hold)
    second = threading.Thread(target=waiter)
    first.start()
    second.start()
    first.join()
    second.join()
    assert result == ['right_withdrawn']


def test_withdrawal_during_review_and_between_find_and_open(tmp_path):
    admission = Admission(store_with(tmp_path, caller()), clock=lambda: NOW)
    admission.check(CID, SAVE, **facts())
    admission.withdraw(CID)
    with pytest.raises(DomainError, match='right_withdrawn'):
        admission.check(CID, REVIEW, **facts())
    store_with(tmp_path, caller())
    admission.check(CID, READ, **facts())
    admission.withdraw(CID)
    with pytest.raises(DomainError, match='right_withdrawn'):
        admission.check(CID, READ, **facts())


def test_missing_or_damaged_rights_file_is_no(tmp_path):
    admission = Admission(RightsStore(tmp_path), clock=lambda: NOW)
    with pytest.raises(DomainError, match='rights_unavailable'):
        admission.check(CID, SAVE, **facts())
    path = tmp_path / (CID + '.json')
    path.write_text('{', encoding='utf-8')
    with pytest.raises(DomainError, match='rights_unavailable'):
        admission.check(CID, SAVE, **facts())
    path.write_text(json.dumps({'credential_id': 'other'}), encoding='utf-8')
    with pytest.raises(DomainError, match='rights_unavailable'):
        admission.check(CID, SAVE, **facts())


def test_two_credentials_are_never_added_together(tmp_path):
    reader = caller(rights=frozenset({READ}))
    writer = caller(seat='mc', credential_id='mc-german-staging', rights=frozenset({SAVE}))
    admission = Admission(store_with(tmp_path, reader, writer), clock=lambda: NOW)
    admission.check(CID, READ, **facts(reader))
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, SAVE, **facts(reader))
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check('mc-german-staging', READ, **facts(writer))


def test_a_read_seat_cannot_save_or_ask_for_review(tmp_path):
    admission = Admission(store_with(tmp_path, caller(rights=frozenset({READ}))), clock=lambda: NOW)
    item = caller(rights=frozenset({READ}))
    admission.check(CID, READ, **facts(item))
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, SAVE, **facts(item))
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, REVIEW, **facts(item))


def test_save_without_review_does_not_need_the_review_right(tmp_path):
    done = []
    item = caller(rights=frozenset({READ, SAVE}))
    admission = Admission(store_with(tmp_path, item),
                          clock=lambda: NOW)
    admission.apply(CID, SAVE, lambda: done.append('saved'), **facts(item))
    assert done == ['saved']
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, REVIEW, **facts(item))


def test_stopped_turn_refuses_a_waiting_change(tmp_path):
    admission = Admission(store_with(tmp_path, caller()), clock=lambda: NOW)
    with pytest.raises(DomainError, match='record_refused'):
        admission.apply(CID, SAVE, lambda: 'no', **facts(live_turn=False))


def test_expired_right_is_refused(tmp_path):
    admission = Admission(store_with(tmp_path, caller(expires_at=NOW - 1)), clock=lambda: NOW)
    with pytest.raises(DomainError, match='right_expired'):
        admission.check(CID, READ, **facts(caller(expires_at=NOW - 1)))


def test_caller_from_a_verified_request_omits_the_secret():
    profile = KeyProfile('cos-german-staging', 'robert', 'cos', 'staging', 'german',
                         frozenset({READ, SAVE}), b'k' * 32, numeric_user_id=7,
                         installation='production')
    request = VerifiedRequest(profile, 'POST', '/internal/domain-api/v1/german/tutor/exchanges',
                              'a' * 32, '12345678-1234-4234-8234-123456789abc', 'b' * 64,
                              SAVE, NOW + 30, '2', 'change', None)
    described = caller_from_verified(request, kind='agent')
    assert described.seat == 'cos' and described.principal == 'robert'
    assert SAVE in described.rights and 'k' * 32 not in json.dumps(described.wire())
    assert described.proved_by == 'signed_request'


def test_a_replaced_holder_is_refused(tmp_path):
    original = caller()
    store = store_with(tmp_path, original)
    admission = Admission(store, clock=lambda: NOW)
    admission.check(CID, SAVE, **facts(original))
    store.write(caller(numeric_user_id=8))
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, SAVE, **facts(original))


def test_turn_and_record_are_read_inside_the_lock(tmp_path):
    live = {'turn': True}
    admission = Admission(store_with(tmp_path, caller()), clock=lambda: NOW)
    started, result = threading.Event(), []

    def hold():
        with admission._lock:
            started.set()
            time.sleep(0.05)
            live['turn'] = False

    def waiter():
        started.wait(1)
        try:
            admission.check(CID, SAVE, **facts(live_turn=lambda: live['turn']))
            result.append('yes')
        except DomainError as error:
            result.append(error.code)

    first = threading.Thread(target=hold)
    second = threading.Thread(target=waiter)
    first.start()
    second.start()
    first.join()
    second.join()
    assert result == ['record_refused']


def test_two_handles_share_the_store_lock_and_damaged_expiry_is_refused(tmp_path):
    store_with(tmp_path, caller())
    first = Admission(RightsStore(tmp_path), clock=lambda: NOW)
    second = Admission(RightsStore(tmp_path), clock=lambda: NOW)
    started, result = threading.Event(), []

    def hold():
        with first._lock:
            started.set()
            time.sleep(0.05)
            first.withdraw(CID)

    def waiter():
        started.wait(1)
        try:
            second.check(CID, SAVE, **facts())
            result.append('yes')
        except DomainError as error:
            result.append(error.code)

    one = threading.Thread(target=hold)
    two = threading.Thread(target=waiter)
    one.start()
    two.start()
    one.join()
    two.join()
    assert result == ['right_withdrawn']
    path = tmp_path / (CID + '.json')
    path.write_text(json.dumps({
        'kind': 'agent', 'seat': 'cos', 'principal': 'robert', 'installation': 'production',
        'environment': 'staging', 'domain': 'german', 'proved_by': 'signed_request',
        'credential_id': CID, 'rights': [SAVE], 'expires_at': 'soon', 'withdrawn': False,
        'numeric_user_id': 7,
    }), encoding='utf-8')
    with pytest.raises(DomainError, match='rights_unavailable'):
        first.check(CID, SAVE, **facts())
    path.write_text(json.dumps({
        'kind': 'agent', 'seat': 'cos', 'principal': 'robert', 'installation': 'production',
        'environment': 'staging', 'domain': 'german', 'proved_by': 'signed_request',
        'credential_id': CID, 'rights': [SAVE], 'expires_at': NOW + 30, 'withdrawn': 1,
        'numeric_user_id': 7,
    }), encoding='utf-8')
    with pytest.raises(DomainError, match='rights_unavailable'):
        first.check(CID, SAVE, **facts())


def test_omitting_the_verified_caller_or_the_facts_is_refused(tmp_path):
    item = caller()
    store = store_with(tmp_path, item)
    admission = Admission(store, clock=lambda: NOW)
    store.write(caller(numeric_user_id=8))
    with pytest.raises((TypeError, DomainError)):
        admission.check(CID, SAVE)
    with pytest.raises((TypeError, DomainError)):
        admission.check(CID, SAVE, expected=item)
    with pytest.raises((TypeError, DomainError)):
        admission.check(CID, SAVE, expected=item, record_ok=True)


def test_a_right_must_belong_to_the_credential_domain(tmp_path):
    portuguese_save = tutor_right('portuguese', 'save')
    with pytest.raises(DomainError, match='caller_invalid'):
        caller(rights=frozenset({SAVE, portuguese_save}))
    item = caller()
    admission = Admission(store_with(tmp_path, item), clock=lambda: NOW)
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(CID, portuguese_save, expected=item, record_ok=True, live_turn=True)


def test_withdraw_on_missing_or_damaged_raises(tmp_path):
    admission = Admission(RightsStore(tmp_path), clock=lambda: NOW)
    with pytest.raises(DomainError, match='rights_unavailable'):
        admission.withdraw(CID)
    path = tmp_path / (CID + '.json')
    path.write_text('{', encoding='utf-8')
    with pytest.raises(DomainError, match='rights_unavailable'):
        admission.withdraw(CID)


def test_infinite_expiry_is_refused():
    with pytest.raises(DomainError, match='caller_invalid|rights_unavailable'):
        caller(expires_at=float('inf'))


def test_signed_owner_label_does_not_carry_owner_authority():
    owner = caller(kind='person', seat='owner', credential_id='owner-german-staging')
    assert not owner.carries_owner_authority()


def _change_then_withdraw(directory, cid, conn):
    from core.domain_api.admission import Admission, RightsStore
    from core.domain_api.contract import DomainError

    admission = Admission(RightsStore(directory), clock=lambda: NOW)
    item = admission.store.load(cid)
    conn.send('ready')
    conn.recv()
    try:
        def change():
            conn.send('changing')
            conn.recv()
            return 'saved'

        admission.apply(cid, SAVE, change, expected=item, record_ok=True, live_turn=True)
        conn.send('changed')
    except DomainError as error:
        conn.send(error.code)


def test_other_process_withdrawal_is_after_the_change(tmp_path):
    import multiprocessing

    store_with(tmp_path, caller())
    ctx = multiprocessing.get_context('spawn')
    parent, child = ctx.Pipe()
    worker = ctx.Process(target=_change_then_withdraw, args=(str(tmp_path), CID, child), daemon=True)
    worker.start()
    assert parent.recv() == 'ready'
    parent.send('go')
    assert parent.recv() == 'changing'
    withdrawn = []

    def withdraw_now():
        try:
            Admission(RightsStore(tmp_path), clock=lambda: NOW).withdraw(CID)
            withdrawn.append('withdrawn')
        except DomainError as error:
            withdrawn.append(error.code)

    waiter = threading.Thread(target=withdraw_now)
    waiter.start()
    time.sleep(0.1)
    assert withdrawn == []
    parent.send('finish')
    assert parent.recv() == 'changed'
    waiter.join(2)
    worker.join(2)
    assert withdrawn == ['withdrawn']
    with pytest.raises(DomainError, match='right_withdrawn'):
        Admission(RightsStore(tmp_path), clock=lambda: NOW).check(
            CID, SAVE, expected=caller(), record_ok=True, live_turn=True)


def test_store_lock_releases_on_open_and_flock_failure(tmp_path, monkeypatch):
    lock = StoreLock(tmp_path)

    def unavailable(*args, **kwargs):
        raise OSError('fixture')

    with monkeypatch.context() as patch:
        patch.setattr('core.domain_api.admission.os.open', unavailable)
        with pytest.raises(OSError):
            with lock:
                pytest.fail('entered')
    acquired = threading.Event()

    def retry():
        with lock:
            acquired.set()

    waiter = threading.Thread(target=retry, daemon=True)
    waiter.start()
    assert acquired.wait(1)
    waiter.join(1)

    def fail_flock(*args, **kwargs):
        raise OSError('flock')

    with monkeypatch.context() as patch:
        patch.setattr('core.domain_api.admission.fcntl.flock', fail_flock)
        with pytest.raises(OSError):
            with lock:
                pytest.fail('entered')
    acquired.clear()
    waiter = threading.Thread(target=retry, daemon=True)
    waiter.start()
    assert acquired.wait(1)
    waiter.join(1)
    with lock:
        with lock:
            pass
