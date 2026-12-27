"""The owner's Stop reaches a tutor that is still working: contract section 1, design cases 14 to 16.

The tutor is the real one, over real local HTTP. The Stop is recorded where each partner records it.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from werkzeug.serving import make_server

from core import platform_ids
from core.domain_api.client import DomainClient, Endpoint
from core.domain_api.contract import DomainError, KeyProfile, RequestOrigin, TransportUnknown
from core.domain_operations.stop_sender import KEEP_S, StopSender
from core.domain_operations.tutor_api import TutorClient
from domains.cos.binding import BindingStore
from minimoi_portal.guild_ui import mc_tools_wiring as wiring
from test_tutor_api import postgres, signed
from test_tutor_runtime import INSTANCE, TEST_ENV, ledger, runtime
from test_tutor_sessions import tutor

CNV, TRN = platform_ids.make('cnv'), platform_ids.make('trn')


def wait_for(check, seconds=5):
    until = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < until
        time.sleep(0.01)


class Partner:
    """A client that records its stop notes, or fails to send them."""

    def __init__(self, rights=('save', 'read'), fail=None, language='german'):
        self.language, self.base = language, '/internal/domain-api/v1/' + language + '/tutor'
        self.notes, self.fail = [], fail
        self.client = SimpleNamespace(tell=self.tell, profile=SimpleNamespace(
            installation='production', capabilities={language + '.tutor.' + right for right in rights}))

    def tell(self, route, body, *, origin, capability):
        self.notes.append((route, body, origin, capability))
        if self.fail:
            raise self.fail
        return SimpleNamespace(status=200, body={'stopped': True})


def test_only_calls_still_out_for_that_turn_get_a_note():
    sender, mine, other, done = StopSender(), Partner(), Partner(), Partner()
    with sender.out('turn-1', done, CNV, TRN):
        pass
    with sender.out('turn-1', mine, CNV, TRN), sender.out('turn-2', other, CNV, TRN):
        sender.stop('turn-1')
        sender.stop('turn-1')
        wait_for(lambda: mine.notes)
    sender.stop('turn-1')
    time.sleep(0.05)
    assert mine.notes == [('/internal/domain-api/v1/german/tutor/stops', dict(conversation_id=CNV, requesting_turn=TRN),
                           RequestOrigin('production', CNV, TRN), 'german.tutor.save')]
    assert not other.notes and not done.notes and not sender._calls


def test_either_right_is_enough():
    sender, reader = StopSender(), Partner(rights=('read',))
    with sender.out('turn', reader, CNV, TRN):
        sender.stop('turn')
        wait_for(lambda: reader.notes)
    assert reader.notes[0][3] == 'german.tutor.read'


def test_a_correction_still_running_is_remembered_for_a_turns_life():
    now = [0]
    sender, partner = StopSender(clock=lambda: now[0]), Partner()
    for turn in ('early', 'late'):
        with sender.out(turn, partner, CNV, TRN) as call:
            call.keep = True
        now[0] += KEEP_S / 2
    with sender.out('next', partner, CNV, TRN):
        assert set(sender._calls) == {'late', 'next'}
    sender.stop('early')
    assert not partner.notes
    sender.stop('late')
    wait_for(lambda: partner.notes)


@pytest.mark.parametrize('fail', [TransportUnknown(), RuntimeError('x'), None])
def test_a_lost_note_never_reaches_stop(fail, caplog):
    sender = StopSender()
    partner = Partner(fail=fail, rights=('save',) if fail else ('word',))
    with sender.out('turn', partner, CNV, TRN):
        assert sender.stop('turn') is None
        wait_for(lambda: 'stop note' in caplog.text)
    assert CNV not in caplog.text and TRN not in caplog.text


def test_stop_does_not_wait_for_a_silent_tutor(tmp_path):
    """The real client against a server that never answers. Recording the Stop returns at once."""
    import socket
    with socket.socket() as silent:
        silent.bind(('127.0.0.1', 0))
        silent.listen()
        profile = KeyProfile('cos-german-dev', 'robert', 'cos', 'dev', 'german', frozenset({'german.tutor.save'}),
                             b'k' * 32, installation='production')
        client = TutorClient(DomainClient(profile, Endpoint('german', '127.0.0.1', silent.getsockname()[1]), version='2'))
        sender, bindings = StopSender(), BindingStore(tmp_path / 'live.db', 'dev')
        bindings.on_stop = sender.stop
        with sender.out('turn', client, CNV, TRN):
            started = time.monotonic()
            bindings.revoke('turn', 'owner_stop')
            assert time.monotonic() - started < 0.5


def test_cos_tells_only_a_real_stop(tmp_path, caplog):
    bindings, heard = BindingStore(tmp_path / 'live.db', 'dev'), []
    bindings.revoke('no-listener', 'owner_stop')
    bindings.on_stop = heard.append
    for turn, reason in (('a', 'owner_stop'), ('b', 'meeting_stop'), ('c', 'turn_ended'), ('d', 'admission_lost')):
        bindings.revoke(turn, reason)
    assert heard == ['a', 'b']

    def broken(turn):
        raise RuntimeError
    bindings.on_stop = broken
    bindings.revoke('e', 'owner_stop')
    with bindings._tx() as db:
        assert {row[0] for row in db.execute('SELECT turn_id FROM stops')} >= {'a', 'b', 'e'}


def mc_stop(monkeypatch, connect, ledger_id, generation):
    """The Stop that Master Craftsman's page and rooms both call."""
    monkeypatch.setattr(wiring, 'settings', lambda environ: dict(dsn='x', principal='owner', environment=TEST_ENV))
    monkeypatch.setattr(wiring, '_connect', lambda dsn: connect)
    services = SimpleNamespace(mc=SimpleNamespace(kind='openclaw', chat_model='openclaw/mc-chat', session_user=str))
    turn = SimpleNamespace(claim=SimpleNamespace(ledger_id=ledger_id, generation=generation))
    return wiring.binder(services, turn, environ={}, principal='owner', conversation_id='c', note_id='n',
                         session_conversation_id='c').revoke


def test_mc_tells_the_tutors_even_when_the_record_fails(monkeypatch):
    def broken():
        raise RuntimeError
    heard = []
    monkeypatch.setattr(wiring, '_TUTOR_STOPS', [SimpleNamespace(stop=heard.append)])
    number = uuid4().int % 10**9
    assert mc_stop(monkeypatch, broken, number, 3)() == 'fenced' and heard == [f'ledger:{number}:3']

    def bad(turn):
        raise RuntimeError
    monkeypatch.setattr(wiring, '_TUTOR_STOPS', [SimpleNamespace(stop=bad)])
    assert mc_stop(monkeypatch, broken, number + 1, 1)() == 'fenced'


@pytest.mark.parametrize('runtime', ['cos', 'mc'], indirect=True)
def test_a_stop_ends_a_running_correction_at_the_tutor(runtime, signed, tutor, request, monkeypatch):
    """The save stays, its correction is never attached, and the partner gets no answer to use."""
    call, adapter, folder, item, _ = runtime
    _, _, _, _, app, _ = signed
    store, _, provider, _, corrected = tutor
    seat, sender = item.origin.partner, StopSender()
    http = make_server('127.0.0.1', 0, app, threaded=True)
    worker = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
    worker.start()
    partner = adapter()
    partner.stops = sender
    partner.clients[item.language].client.endpoint = Endpoint(item.language, '127.0.0.1', http.server_port)
    bound, noted = [], threading.Event()
    serve, send = partner.serve, sender._send
    partner.serve = lambda seat, binding, *a, **k: bound.append(binding) or serve(seat, binding, *a, **k)
    sender._send = lambda call: (send(call), noted.set())
    running, resume = threading.Event(), threading.Event()

    def slow(*args, **kwargs):
        running.set()
        assert resume.wait(15)
        return provider.return_value
    provider.side_effect = slow
    if seat == 'cos':
        bindings = BindingStore(folder.parent / 'bindings/live.db', TEST_ENV)
        bindings.on_stop = sender.stop

        def stop():
            assert bindings.revoke(bound[0].turn_id, 'owner_stop')
    else:
        monkeypatch.setattr(wiring, '_TUTOR_STOPS', [sender])

        def stop():
            assert mc_stop(monkeypatch, request.getfixturevalue('ledger'), bound[0].ledger_id,
                           bound[0].generation)() == 'revoked'
    try:
        with ThreadPoolExecutor(1) as pool:
            answer = pool.submit(call, partner)
            try:
                assert running.wait(8)
                started = time.monotonic()
                stop()
                assert time.monotonic() - started < 2 and not answer.done()
                assert noted.wait(6)            # the tutor took the note while its correction was running
                assert not answer.done()
            finally:
                resume.set()
            said = answer.result(10)
    finally:
        http.shutdown()
        worker.join()
        http.server_close()
    # Joint contract §8.5: keep the signed receipt, but the stopped tool
    # receives no reference, correction or selected words.
    assert (said["status"], said["code"], said["data"]) == ("done", "saved_turn_ended", {})
    assert corrected not in json.dumps(said) and item.turns[-1].text not in json.dumps(said)
    journal, = folder.glob("*.json")
    saved = json.loads(journal.read_text())
    assert "selection" not in saved and saved["receipt"]["reference"]["domain"] == item.language
    provider.assert_called_once()
    kept = json.dumps([json.loads(p.read_text()) for p in store.root.rglob('*.json')], ensure_ascii=False)
    assert corrected not in kept
