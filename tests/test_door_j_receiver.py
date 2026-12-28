"""Part J of the door: one running copy, provisioned keys, signed partner access."""
from __future__ import annotations

import json
import multiprocessing
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from core.domain_api.admission import Admission, RightsStore, caller_from_verified, tutor_right
from core.domain_api.contract import DomainError, packed
from core.domain_api.protocol import VERSION_2, request_headers
from core.domain_api.provision import (
    caller_path, load_caller_profile, load_receiver_profiles, provision_tutor_keys, receiver_path,
)
from core.domain_api.receiver import ReceiverLock, SignedReceiver

NOW = 1_800_000_000
QUERY = '/internal/domain-api/v1/german/tutor/exchanges/query'
SAVE = '/internal/domain-api/v1/german/tutor/exchanges'
OP = '12345678-1234-4234-8234-123456789abc'
CNV = 'cnv-' + 'a' * 32
TRN = 'trn-' + 'b' * 32
TRN2 = 'trn-' + 'c' * 32
READ = tutor_right('german', 'read')
SAVE_RIGHT = tutor_right('german', 'save')
REVIEW = tutor_right('german', 'review')


class Clock:
    def __init__(self, wall=NOW, mono=100.0):
        self.wall = wall
        self.mono = mono

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def advance(self, seconds):
        self.wall += seconds
        self.mono += seconds


def origin(**kwargs):
    from core.domain_api.contract import RequestOrigin
    params = dict(installation='production', conversation_id=CNV, turn_id=TRN)
    params.update(kwargs)
    return RequestOrigin(**params)


def save_raw():
    return packed(dict(
        conversation_id=CNV, requesting_turn=TRN,
        turns=[{'speaker': 'owner', 'text': 'Hallo', 'turn_id': TRN2}],
        review_requested=False,
    ))


def query_raw():
    return packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})


def signed(profile, *, route, raw, operation, kind, now=NOW, method='POST', **origin_fields):
    return request_headers(
        profile, method=method, route=route, raw=raw, operation=operation, now=now,
        version=VERSION_2, origin=origin(**origin_fields), kind=kind,
    )


def provision(tmp_path):
    return provision_tutor_keys(
        tmp_path, environment='staging', installation='production',
        principal='robert', numeric_user_id=7,
    )


def open_receiver(tmp_path, clock, *, actor='cos', wait_s=0, domain='german'):
    registry = load_receiver_profiles(
        tmp_path, domain=domain, installation='production', environment='staging',
        allowed_actors={actor},
    )
    return SignedReceiver.open(
        domain=domain, environment='staging', installation='production',
        folder=tmp_path / 'locks' / domain, lookup=registry.lookup, allowed_actors={actor},
        wait_s=wait_s, clock=clock.time, monotonic=clock.monotonic,
    )


def test_pages_stay_open_during_the_wait_and_without_the_lock(tmp_path):
    clock = Clock()
    provision(tmp_path)
    receiver = open_receiver(tmp_path, clock, wait_s=33)
    assert receiver.pages_open()
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    raw = query_raw()
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', now=clock.wall)
    with pytest.raises(DomainError, match='startup_quarantine'):
        receiver.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    receiver.close()
    busy = ReceiverLock.acquire(
        tmp_path / 'locks' / 'german', domain='german', installation='production',
        environment='staging', wait_s=0, monotonic=clock.monotonic)
    assert SignedReceiver(busy, receiver.auth, allowed_actors={'cos'}).pages_open()
    busy.close()


def test_signed_calls_work_after_the_wait(tmp_path):
    clock = Clock()
    provision(tmp_path)
    receiver = open_receiver(tmp_path, clock, wait_s=33)
    clock.advance(33)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    raw = query_raw()
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', now=clock.wall)
    verified = receiver.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    assert verified.profile.actor == 'cos'
    assert 'secret' not in caller_from_verified(verified, kind='agent').wire()
    receiver.close()


def test_a_copied_request_is_refused_after_restart(tmp_path):
    clock = Clock()
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    raw = save_raw()
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change', now=clock.wall,
                     selected_message_ids=(TRN2,))
    first = open_receiver(tmp_path, clock, wait_s=0)
    first.verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=SAVE_RIGHT)
    first.close()
    second = open_receiver(tmp_path, clock, wait_s=33)
    with pytest.raises(DomainError, match='startup_quarantine'):
        second.verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=SAVE_RIGHT)
    clock.advance(33)
    with pytest.raises(DomainError, match='signature_expired'):
        second.verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=SAVE_RIGHT)
    fresh = signed(key, route=SAVE, raw=raw, operation=OP, kind='change', now=clock.wall,
                   selected_message_ids=(TRN2,))
    second.verify(method='POST', route=SAVE, raw=raw, headers=fresh, capability=SAVE_RIGHT)
    second.close()


def test_dev_key_and_the_other_tutor_and_the_other_partner_are_refused(tmp_path):
    from dataclasses import replace

    clock = Clock()
    provision(tmp_path)
    registry = load_receiver_profiles(
        tmp_path, domain='german', installation='production', environment='staging',
        allowed_actors={'cos', 'mc'},
    )
    german = SignedReceiver.open(
        domain='german', environment='staging', installation='production',
        folder=tmp_path / 'locks' / 'german', lookup=registry.lookup, allowed_actors={'cos'},
        wait_s=0, clock=clock.time, monotonic=clock.monotonic,
    )
    portuguese = load_caller_profile(tmp_path, actor='cos', domain='portuguese', environment='staging')
    mc = load_caller_profile(tmp_path, actor='mc', domain='german', environment='staging')
    cos = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    raw = query_raw()
    with pytest.raises(DomainError, match='route_invalid'):
        signed(portuguese, route=QUERY, raw=raw, operation='', kind='question')
    other_host = signed(mc, route=QUERY, raw=raw, operation='', kind='question')
    with pytest.raises(DomainError, match='scope_denied'):
        german.verify(method='POST', route=QUERY, raw=raw, headers=other_host, capability=READ)
    dev = replace(cos, environment='dev')
    stale = signed(dev, route=QUERY, raw=raw, operation='', kind='question')
    with pytest.raises(DomainError, match='authentication_required|scope_denied'):
        german.verify(method='POST', route=QUERY, raw=raw, headers=stale, capability=READ)
    german.close()


def test_neither_partner_folder_holds_the_others_key(tmp_path):
    provision(tmp_path)
    cos_dir = tmp_path / 'callers' / 'cos'
    mc_dir = tmp_path / 'callers' / 'mc'
    assert {p.name for p in cos_dir.iterdir()} == {'german.staging.json', 'portuguese.staging.json'}
    assert {p.name for p in mc_dir.iterdir()} == {'german.staging.json', 'portuguese.staging.json'}
    for path in (cos_dir, mc_dir):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
        for child in path.iterdir():
            assert stat.S_IMODE(child.stat().st_mode) == 0o600
    os.chmod(mc_dir, 0)
    try:
        with pytest.raises(OSError):
            (mc_dir / 'german.staging.json').read_bytes()
        load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    finally:
        os.chmod(mc_dir, 0o700)
    german_ids = {
        load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging').key_id,
        load_caller_profile(tmp_path, actor='mc', domain='german', environment='staging').key_id,
    }
    assert german_ids == {'cos-german-staging', 'mc-german-staging'}
    with pytest.raises(DomainError, match='key_already_present'):
        provision(tmp_path)


def test_read_save_and_review_stay_separate_on_provisioned_keys(tmp_path):
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='mc', domain='german', environment='staging')
    assert {READ, SAVE_RIGHT, REVIEW} <= key.capabilities
    store = RightsStore(tmp_path / 'rights')
    clock = Clock()
    receiver = open_receiver(tmp_path, clock, actor='mc', wait_s=0)
    verified_headers_raw = query_raw()
    headers = signed(key, route=QUERY, raw=verified_headers_raw, operation='', kind='question')
    verified = receiver.verify(
        method='POST', route=QUERY, raw=verified_headers_raw, headers=headers, capability=READ)
    caller = caller_from_verified(verified, kind='agent')
    reader = type(caller)(
        caller.kind, caller.seat, caller.principal, caller.installation, caller.environment,
        caller.domain, caller.proved_by, caller.credential_id, frozenset({READ}),
        caller.expires_at, False, caller.numeric_user_id)
    store.write(reader)
    admission = Admission(store, clock=clock.time)
    admission.check(key.key_id, READ, expected=reader, record_ok=True, live_turn=True)
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(key.key_id, SAVE_RIGHT, expected=reader, record_ok=True, live_turn=True)
    writer = type(caller)(
        caller.kind, caller.seat, caller.principal, caller.installation, caller.environment,
        caller.domain, caller.proved_by, caller.credential_id, frozenset({READ, SAVE_RIGHT}),
        caller.expires_at, False, caller.numeric_user_id)
    store.write(writer)
    admission.apply(key.key_id, SAVE_RIGHT, lambda: 'saved', expected=writer,
                    record_ok=True, live_turn=True)
    with pytest.raises(DomainError, match='scope_denied'):
        admission.check(key.key_id, REVIEW, expected=writer, record_ok=True, live_turn=True)
    receiver.close()


def test_stopped_turn_does_not_apply_and_an_earlier_save_is_reported(tmp_path):
    clock = Clock()
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    receiver = open_receiver(tmp_path, clock, wait_s=0)
    raw = save_raw()
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change',
                     selected_message_ids=(TRN2,))
    verified = receiver.verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=SAVE_RIGHT)
    store = RightsStore(tmp_path / 'rights')
    store.write(caller_from_verified(verified, kind='agent'))
    admission = Admission(store, clock=clock.time)
    shown = []
    with pytest.raises(DomainError, match='record_refused'):
        receiver.apply(verified, admission, SAVE_RIGHT, lambda: shown.append('saved') or 'new',
                       record_ok=True, live_turn=False)
    assert shown == []
    result = receiver.apply(
        verified, admission, SAVE_RIGHT, lambda: shown.append('again') or 'new',
        record_ok=True, live_turn=False, already_done={'reference': 'ex-1'})
    assert result == {'reference': 'ex-1'}
    assert shown == []
    receiver.close()


def test_replaced_lock_file_stops_signed_calls(tmp_path):
    clock = Clock()
    provision(tmp_path)
    first = open_receiver(tmp_path, clock, wait_s=0)
    lock_path = tmp_path / 'locks' / 'german' / 'german.production.staging.lock'
    os.unlink(lock_path)
    second = open_receiver(tmp_path, clock, wait_s=0)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    raw = query_raw()
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question')
    with pytest.raises(DomainError, match='receiver_lock_lost'):
        first.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    second.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    assert first.pages_open() and second.pages_open()
    first.close()
    second.close()


def _lock_worker(folder, conn):
    from core.domain_api.contract import DomainError
    from core.domain_api.receiver import ReceiverLock
    try:
        lock = ReceiverLock.acquire(
            Path(folder), domain='german', installation='production', environment='staging', wait_s=0)
        conn.send('held')
        conn.recv()
        lock.close()
        conn.send('released')
    except DomainError as error:
        conn.send(error.code)


def test_two_processes_never_both_accept(tmp_path):
    ctx = multiprocessing.get_context('spawn')
    left_a, right_a = ctx.Pipe()
    left_b, right_b = ctx.Pipe()
    folder = str(tmp_path / 'locks' / 'german')
    one = ctx.Process(target=_lock_worker, args=(folder, right_a), daemon=True)
    two = ctx.Process(target=_lock_worker, args=(folder, right_b), daemon=True)
    one.start()
    assert left_a.recv() == 'held'
    two.start()
    assert left_b.recv() == 'receiver_busy'
    left_a.send('release')
    assert left_a.recv() == 'released'
    one.join(2)
    two.join(2)
    three_left, three_right = ctx.Pipe()
    three = ctx.Process(target=_lock_worker, args=(folder, three_right), daemon=True)
    three.start()
    assert three_left.recv() == 'held'
    three_left.send('release')
    assert three_left.recv() == 'released'
    three.join(2)


def test_setup_script_prints_ids_not_secrets(tmp_path):
    import subprocess
    import sys
    script = Path(__file__).resolve().parents[1] / 'scripts' / 'domain_api' / 'provision_tutor_keys.py'
    result = subprocess.run(
        [sys.executable, str(script), '--root', str(tmp_path / 'keys'),
         '--principal', 'robert', '--numeric-user-id', '7'],
        check=True, capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert 'cos-german-staging' in result.stdout
    assert 'mc-portuguese-staging' in result.stdout
    assert 'secret' not in result.stdout.lower()
    assert 'secret_hex' not in result.stdout


def test_public_open_uses_the_wall_clock_when_none_is_supplied(tmp_path):
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    registry = load_receiver_profiles(
        tmp_path, domain='german', installation='production', environment='staging',
        allowed_actors={'cos'})
    tick = [0.0]
    receiver = SignedReceiver.open(
        domain='german', environment='staging', installation='production',
        folder=tmp_path / 'locks' / 'german', lookup=registry.lookup, allowed_actors={'cos'},
        monotonic=lambda: tick[0])
    try:
        tick[0] = 33.0
        raw = query_raw()
        headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', now=time.time())
        receiver.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    finally:
        receiver.close()


def test_already_done_needs_current_read_and_writes_nothing(tmp_path):
    from dataclasses import replace

    clock = Clock()
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    receiver = open_receiver(tmp_path, clock, wait_s=0)
    raw = save_raw()
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change',
                     selected_message_ids=(TRN2,))
    verified = receiver.verify(method='POST', route=SAVE, raw=raw, headers=headers,
                               capability=SAVE_RIGHT)
    store = RightsStore(tmp_path / 'rights')
    save_only = replace(caller_from_verified(verified, kind='agent'),
                        rights=frozenset({SAVE_RIGHT}))
    store.write(save_only)
    admission = Admission(store, clock=clock.time)
    shown = []
    with pytest.raises(DomainError, match='scope_denied|record_refused'):
        receiver.apply(verified, admission, SAVE_RIGHT, lambda: shown.append('saved') or 'new',
                       record_ok=True, live_turn=True, already_done={'reference': 'private'})
    assert shown == []
    store.write(replace(save_only, rights=frozenset({READ, SAVE_RIGHT})))
    with pytest.raises(DomainError, match='record_refused'):
        receiver.apply(verified, admission, SAVE_RIGHT, lambda: shown.append('saved') or 'new',
                       record_ok=False, live_turn=True, already_done={'reference': 'private'})
    assert shown == []
    result = receiver.apply(
        verified, admission, SAVE_RIGHT, lambda: shown.append('again') or 'new',
        record_ok=True, live_turn=False, already_done={'reference': 'ex-1'})
    assert result == {'reference': 'ex-1'}
    assert shown == []
    receiver.close()


def test_lock_loss_during_the_admission_wait_writes_nothing(tmp_path):
    clock = Clock()
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    receiver = open_receiver(tmp_path, clock, wait_s=0)
    raw = save_raw()
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change',
                     selected_message_ids=(TRN2,))
    verified = receiver.verify(method='POST', route=SAVE, raw=raw, headers=headers,
                               capability=SAVE_RIGHT)
    store = RightsStore(tmp_path / 'rights')
    store.write(caller_from_verified(verified, kind='agent'))
    admission = Admission(store, clock=clock.time)
    started = threading.Event()
    shown = []
    lock_path = tmp_path / 'locks' / 'german' / 'german.production.staging.lock'

    def hold():
        with admission._lock:
            started.set()
            time.sleep(0.05)
            os.unlink(lock_path)

    holder = threading.Thread(target=hold)
    holder.start()
    started.wait(1)
    with pytest.raises(DomainError, match='receiver_lock_lost'):
        receiver.apply(verified, admission, SAVE_RIGHT, lambda: shown.append('saved') or 'new',
                       record_ok=True, live_turn=True)
    holder.join()
    assert shown == []
    receiver.close()


def test_close_is_idempotent_and_does_not_release_another_owner(tmp_path):
    clock = Clock()
    folder = tmp_path / 'locks' / 'german'
    first = ReceiverLock.acquire(
        folder, domain='german', installation='production', environment='staging',
        wait_s=0, monotonic=clock.monotonic)
    first.close()
    first.close()
    second = ReceiverLock.acquire(
        folder, domain='german', installation='production', environment='staging',
        wait_s=0, monotonic=clock.monotonic)
    first.close()
    with pytest.raises(DomainError, match='receiver_busy'):
        ReceiverLock.acquire(
            folder, domain='german', installation='production', environment='staging',
            wait_s=0, monotonic=clock.monotonic)
    second.close()


def test_existing_data_folder_mode_is_left_alone(tmp_path):
    data = tmp_path / 'data' / 'german'
    data.mkdir(parents=True)
    os.chmod(data, 0o755)
    lock = ReceiverLock.acquire(
        data, domain='german', installation='production', environment='staging', wait_s=0)
    try:
        assert stat.S_IMODE(data.stat().st_mode) == 0o755
    finally:
        lock.close()


def test_keys_are_refused_under_data_and_profiles_are_strict(tmp_path):
    from core.domain_api.provision import decode_profile, provision_tutor_keys

    with pytest.raises(DomainError, match='key_location_invalid'):
        provision_tutor_keys(
            tmp_path / 'data' / 'keys', environment='staging', installation='production',
            principal='robert', numeric_user_id=7)
    provision(tmp_path)
    path = caller_path(tmp_path, actor='cos', domain='german', environment='staging')
    document = json.loads(path.read_text(encoding='utf-8'))
    document['enabled'] = 'false'
    path.write_text(json.dumps(document), encoding='utf-8')
    os.chmod(path, 0o600)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    document['enabled'] = False
    document['requests_per_minute'] = '60'
    path.write_text(json.dumps(document), encoding='utf-8')
    os.chmod(path, 0o600)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    path.write_text('{', encoding='utf-8')
    os.chmod(path, 0o600)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    with pytest.raises(DomainError, match='key_profile_invalid'):
        decode_profile({'secret_hex': 'ab'})
    document = json.loads(
        caller_path(tmp_path, actor='mc', domain='german', environment='staging').read_text())
    world = tmp_path / 'world.json'
    world.write_text(json.dumps(document), encoding='utf-8')
    os.chmod(world, 0o644)
    with pytest.raises(DomainError, match='key_profile_invalid'):
        decode_profile(json.loads(world.read_text()), path=world)


def test_half_written_keys_can_be_finished_and_word_is_issued(tmp_path):
    from core.domain_api.provision import encode_profile, make_tutor_profile, write_private

    profile = make_tutor_profile(
        actor='cos', domain='german', environment='staging', installation='production',
        principal='robert', numeric_user_id=7)
    caller = caller_path(tmp_path, actor='cos', domain='german', environment='staging')
    write_private(caller, encode_profile(profile))
    rows = provision_tutor_keys(
        tmp_path, environment='staging', installation='production',
        principal='robert', numeric_user_id=7)
    assert any(row['key_id'] == 'cos-german-staging' for row in rows)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    assert tutor_right('german', 'word') in key.capabilities
    mc = load_caller_profile(tmp_path, actor='mc', domain='portuguese', environment='staging')
    assert tutor_right('portuguese', 'word') in mc.capabilities


def test_setup_script_requires_principal_and_owner_number(tmp_path):
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[1] / 'scripts' / 'domain_api' / 'provision_tutor_keys.py'
    result = subprocess.run(
        [sys.executable, str(script), '--root', str(tmp_path / 'keys')],
        capture_output=True, text=True, cwd=str(Path(__file__).resolve().parents[1]),
    )
    assert result.returncode != 0
    assert 'secret' not in result.stdout.lower()


def test_retry_after_fourth_write_finishes_matching_pairs(tmp_path, monkeypatch):
    import core.domain_api.provision as api

    original = api.write_private
    writes = []

    def interrupted(path, document):
        writes.append(path)
        if len(writes) == 4:
            raise OSError('interrupted')
        original(path, document)

    with monkeypatch.context() as patch:
        patch.setattr(api, 'write_private', interrupted)
        with pytest.raises(OSError):
            provision(tmp_path)
    assert len(writes) == 4
    provision(tmp_path)
    for seat in ('cos', 'mc'):
        for domain in ('german', 'portuguese'):
            key = load_caller_profile(tmp_path, actor=seat, domain=domain, environment='staging')
            registry = load_receiver_profiles(
                tmp_path, domain=domain, installation='production', environment='staging',
                allowed_actors={seat})
            assert registry.lookup(key.key_id) == key
    with pytest.raises(DomainError, match='key_already_present'):
        provision(tmp_path)


def test_failed_open_releases_the_receiver_lock(tmp_path):
    provision(tmp_path)
    registry = load_receiver_profiles(
        tmp_path, domain='german', installation='production', environment='staging',
        allowed_actors={'cos'})
    args = dict(domain='german', environment='staging', installation='production',
                folder=tmp_path / 'locks', lookup=registry.lookup)
    with pytest.raises(DomainError, match='receiver_scope_invalid'):
        SignedReceiver.open(**args, allowed_actors=set())
    receiver = SignedReceiver.open(**args, allowed_actors={'cos'}, wait_s=0)
    receiver.close()


def test_apply_reads_live_turn_inside_admission(tmp_path):
    clock = Clock()
    provision(tmp_path)
    key = load_caller_profile(tmp_path, actor='cos', domain='german', environment='staging')
    receiver = open_receiver(tmp_path, clock, wait_s=0)
    raw = save_raw()
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change',
                     selected_message_ids=(TRN2,))
    verified = receiver.verify(method='POST', route=SAVE, raw=raw, headers=headers,
                               capability=SAVE_RIGHT)
    store = RightsStore(tmp_path / 'rights')
    store.write(caller_from_verified(verified, kind='agent'))
    admission = Admission(store, clock=clock.time)
    live = {'turn': True}
    started, order = threading.Event(), []

    def hold():
        with admission._lock:
            started.set()
            time.sleep(0.05)
            live['turn'] = False
            order.append('cleared')

    def waiter():
        started.wait(1)
        try:
            receiver.apply(
                verified, admission, SAVE_RIGHT, lambda: order.append('saved') or 'new',
                record_ok=True, live_turn=lambda: live['turn'])
            order.append('yes')
        except DomainError as error:
            order.append(error.code)

    first = threading.Thread(target=hold)
    second = threading.Thread(target=waiter)
    first.start()
    second.start()
    first.join()
    second.join()
    assert order == ['cleared', 'record_refused']
    receiver.close()
