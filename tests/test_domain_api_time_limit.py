"""How long one signed call may take: contract section 3. Real loopback HTTP; the limits are shortened together."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import inspect
import threading
import time

import pytest

from core import platform_ids
from core.domain_api import client as wire
from core.domain_api.client import DomainClient, Endpoint, Unknown
from core.domain_api.contract import KeyProfile, RequestOrigin, TransportUnknown, packed

BASE = '/internal/domain-api/v1/german/tutor'
SAVE = BASE + '/exchanges'
CNV, TRN = platform_ids.make('cnv'), platform_ids.make('trn')
OP = '12345678-1234-4234-8234-123456789abc'


def test_only_a_save_with_a_correction_gets_longer():
    asks, plain = packed({'review_requested': True}), packed({'review_requested': False})
    assert wire._time_limit('POST', SAVE, asks) == 25
    assert wire._time_limit('POST', SAVE.replace('german', 'portuguese'), asks) == 25
    for method, route, raw in (('POST', SAVE, plain), ('POST', SAVE, packed({'review_requested': 1})),
                               ('POST', SAVE + '/recover', asks), ('POST', SAVE + '/query', asks),
                               ('POST', BASE + '/stops', asks), ('GET', BASE + '/words/1', b''),
                               ('POST', '/internal/domain-api/v1/guild/board/notes', asks),
                               ('POST', '/internal/domain-api/v1/curator/tutor/exchanges', asks)):
        assert wire._time_limit(method, route, raw) == 5
    assert wire._time_limit('POST', '/internal/domain-api/v1/german/sources', asks) == 2


def test_no_caller_can_name_a_limit():
    for call in (wire._exchange, DomainClient.submit, DomainClient.ask, DomainClient.read, DomainClient._send):
        assert not {name for name in inspect.signature(call).parameters if 'time' in name or 'limit' in name}


@pytest.fixture
def slow(monkeypatch):
    """A tutor that answers after ``wait`` seconds, or sends one byte at a time. 0.5 stands for 5 and 2.5 for 25."""
    monkeypatch.setattr(wire, 'ANSWER_S', 0.5)
    monkeypatch.setattr(wire, 'CORRECTION_S', 2.5)
    state = {'wait': 0, 'trickle': False}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            time.sleep(state['wait'])
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                for _ in range(60 if state['trickle'] else 1):
                    self.wfile.write(b' ')
                    self.wfile.flush()
                    time.sleep(0.1 if state['trickle'] else 0)
            except OSError:
                pass

        def log_message(self, *args):
            pass
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    http.daemon_threads = True
    threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True).start()
    profile = KeyProfile('cos-german-dev', 'robert', 'cos', 'dev', 'german',
                         frozenset({'german.tutor.save', 'german.tutor.read'}), b'k' * 32, installation='production')
    client = DomainClient(profile, Endpoint('german', '127.0.0.1', http.server_port), version='2')
    reached = []
    exchange = client.exchange
    client.exchange = lambda *args: reached.append(exchange(*args)) or reached[-1]
    state['reached'] = reached
    yield state, client
    http.shutdown()
    http.server_close()


def save(client, review):
    started = time.monotonic()
    result = client.submit(SAVE, {'review_requested': review}, operation_id=OP, capability='german.tutor.save',
                           expected_request_digest='0' * 64,
                           origin=RequestOrigin('production', CNV, TRN, (TRN,)))
    assert isinstance(result, Unknown)      # this server never signs; only the time counts here
    return time.monotonic() - started


def test_a_slow_correction_arrives_and_a_plain_save_does_not_wait(slow):
    state, client = slow
    state['wait'] = 1.2
    assert 1.1 < save(client, True) < 2.4 and len(state['reached']) == 1
    assert save(client, False) < 1.1 and len(state['reached']) == 1
    with pytest.raises(TransportUnknown):
        client.ask(SAVE + '/query', {'review_requested': True}, origin=RequestOrigin('production', CNV, TRN),
                   capability='german.tutor.read')
    assert len(state['reached']) == 1


def test_a_slow_stream_cannot_outlast_the_longer_limit(slow):
    state, client = slow
    state['trickle'] = True
    assert 2.3 < save(client, True) < 3.5
    assert save(client, False) < 1.2
    assert not state['reached']
