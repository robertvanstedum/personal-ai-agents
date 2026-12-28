"""A tutor asks a partner's host about its sources: contract section 2, design cases 8 to 11. Real local HTTP."""
import fcntl
import http.client
import json
import logging
import socket
import threading
import time
from uuid import uuid4

from flask import Flask
import pytest
from werkzeug.serving import make_server

from core import names, platform_ids
from core.domain_api.client import DomainClient, HostEndpoint
from core.domain_api.contract import DomainError, KeyProfile, MAX_REQUEST, RequestOrigin, packed
from core.domain_api.protocol import request_headers
from core.domain_api.provision import (load_caller_profile, load_source_caller, load_source_host_keys,
                                       provision_source_keys, provision_tutor_keys)
from core.domain_operations.source_answer import source_blueprint
from core.domain_api.source_client import AskSources, ask_sources_for
from core.domain_operations.tutor_sources import CosTurns, McTurns, TutorSource
from core.partner_identities import bind_messages
from domains.cos import history
from domains.cos.binding import BindingStore
from test_tutor_api import postgres
from test_tutor_runtime import ledger

ENV, INSTALL = 'staging', 'production'
WHERE = dict(environment=ENV, installation=INSTALL)
ROUTE = '/internal/domain-api/v1/german/sources'


@pytest.fixture
def serve():
    """Run a Flask app on a real loopback port."""
    running = []

    def start(app):
        http = make_server('127.0.0.1', 0, app, threaded=True)
        worker = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        running.append((http, worker))
        return http.server_port
    yield start
    for http, worker in running:
        http.shutdown()
        worker.join()
        http.server_close()


class Host:
    """Chief of Staff's own records, his identity map and the route on a real port."""

    def __init__(self, tmp_path, serve):
        self.keys = tmp_path / 'keys'
        provision_source_keys(self.keys, principal=names.principal(), numeric_user_id=71, **WHERE)
        provision_tutor_keys(self.keys, principal=names.principal(), numeric_user_id=71, **WHERE)
        self.history = history.History(tmp_path / 'history', ENV)
        self.folder = tmp_path / 'state'
        self.readers = {'cos', 'mc'}
        self.source = TutorSource(self.folder, INSTALL, 'cos', CosTurns(self.history),
                                  lambda reader, conversation: reader in self.readers, environment=ENV)
        self.registry = load_source_host_keys(self.keys, seat='cos', **WHERE)
        app = Flask(__name__)
        app.register_blueprint(source_blueprint(self.source, self.registry, owner_id=71))
        self.port = serve(app)
        self.ask = self.asker()

    def asker(self, domain='german', port=None):
        return ask_sources_for(self.keys, domain=domain, endpoints={'cos': ('127.0.0.1', port or self.port)}, **WHERE)['cos']

    def talk(self, *lines, title='Talk'):
        """A stored conversation and the platform ids of its turns, as an earlier save would have made them."""
        cid = self.history.create(title)['conversation_id']
        messages = {}
        for text, reply in lines:
            key = 't-' + uuid4().hex
            self.history.begin(dict(schema='minimoi.cos.send/1', conversation_id=cid, turn_id=key, text=text, channel='web'))
            self.history.answer(cid, key, reply)
            messages[key], messages['reply/' + key] = ('owner', text), ('cos', reply)
        known = bind_messages(self.folder, [INSTALL, ENV, names.principal(), 'cos', cid], messages)
        ids = [row['id'] for row in known['turns'].values()]
        return cid, dict(conversation_id=known['conversation'], requesting_turn=ids[-2], turns=ids[:2])


@pytest.fixture
def host(tmp_path, serve, monkeypatch):
    monkeypatch.setattr(history.push_raise, 'reply_saved', lambda *a: None)
    return Host(tmp_path, serve)


def snapshot(folder):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.rglob('*') if p.is_file()}


def test_only_readable_unchanged_exchanges_are_true(host):
    _, good = host.talk(('Ich habe gefahren', 'Ich bin gefahren'), ('Save that', 'Saved'))
    private, hidden = host.talk(('Geheim', 'Ja'), ('Save that', 'Saved'))
    path = host.history._conversation_path(private)
    path.write_text(json.dumps(dict(json.loads(path.read_text()), private=True)))
    unknown = dict(good, conversation_id=platform_ids.make('cnv'))
    questions = [good, hidden, unknown, dict(good, turns=[platform_ids.make('trn')]),
                 dict(good, requesting_turn=good['turns'][1]), dict(good, turns=[]), dict(good, turns='x'),
                 dict(good, turns=good['turns'] * 2), dict(good, turns=[['x']]), dict(good, text='words'), {}, None, good]
    before = snapshot(host.folder), snapshot(host.history.root)
    assert host.ask('mc', questions) == [True] + [False] * 11 + [True]
    assert (snapshot(host.folder), snapshot(host.history.root)) == before
    host.readers.remove('mc')
    assert host.ask('mc', [good]) == [False] and host.ask('cos', [good]) == [True]


def test_a_changed_word_is_seen_without_sending_words(host):
    cid, item = host.talk(('Ich habe gefahren', 'Ich bin gefahren'), ('Save that', 'Saved'))
    assert host.ask('cos', [item]) == [True]
    path = host.history._turns_path(cid)
    path.write_text(path.read_text().replace('Ich bin gefahren', 'Ich bin gelaufen'))
    assert host.ask('cos', [item]) == [False]


def test_a_damaged_or_half_written_record_is_false_and_left_alone(host):
    _, item = host.talk(('Eins', 'Zwei'), ('Save that', 'Saved'))
    _, other = host.talk(('Drei', 'Vier'), ('Save that', 'Saved'))
    record, = [p for p in (host.folder / 'identity-records').glob('*.json')
               if item['conversation_id'] in p.read_text()]
    good = record.read_text()
    for broken in (json.dumps(dict(json.loads(good), transition='x', previous=None)), '{', '{}'):
        record.write_text(broken)
        assert host.ask('cos', [item, other]) == [False, True]
        assert record.read_text() == broken
    record.unlink()
    assert host.ask('cos', [item, other]) == [False, True] and not record.exists()


def test_no_turn_lock_is_needed(host, tmp_path):
    """The asking partner's own turn may be busy. Its bindings and its history lock must not delay the answer."""
    _, item = host.talk(('Eins', 'Zwei'), ('Save that', 'Saved'))
    bindings = BindingStore(tmp_path / 'bindings/live.db', ENV)
    with bindings._tx(), host.history._locked():
        started = time.monotonic()
        assert host.ask('cos', [item]) == [True]
        assert time.monotonic() - started < 1


def test_a_hundred_exchanges_are_asked_in_parts(host):
    lines = [(f'Satz {n} ' + 'lang ' * 40, f'Antwort {n} ' + 'lang ' * 40) for n in range(100)]
    _, item = host.talk(*lines, ('Save that', 'Saved'))
    known = json.loads(next((host.folder / 'identities').glob('*.json')).read_text())['turns']
    ids = [row['id'] for row in known.values()]
    many = [dict(item, turns=ids[2 * n:2 * n + 2]) for n in range(100)]
    assert len(packed(many)) > MAX_REQUEST
    many[40] = dict(many[40], turns=[platform_ids.make('trn')])
    started = time.monotonic()
    assert host.ask('mc', many) == [n != 40 for n in range(100)]
    print('seconds for 100 exchanges:', round(time.monotonic() - started, 3))
    assert host.ask('mc', many + [item]) is None


def test_no_answer_is_none_and_never_no(host, serve):
    """Cases 10 and 11: the tutor can tell a silent host from a refusal."""
    _, item = host.talk(('Eins', 'Zwei'), ('Save that', 'Saved'))
    with socket.socket() as closed:
        closed.bind(('127.0.0.1', 0))
        assert host.asker(port=closed.getsockname()[1])('cos', [item]) is None
    with socket.socket() as silent:
        silent.bind(('127.0.0.1', 0))
        silent.listen()
        started = time.monotonic()
        assert host.asker(port=silent.getsockname()[1])('cos', [item]) is None
        assert time.monotonic() - started < 3
    unsigned = Flask('unsigned')
    unsigned.post(ROUTE)(lambda: {'allowed': [True]})
    assert host.asker(port=serve(unsigned))('cos', [item]) is None
    assert host.ask('german', [item]) is None and host.ask('cos', []) == []


@pytest.mark.parametrize('body', [{'allowed': [1]}, {'allowed': [True, True]}, {'allowed': 'yes'}, {},
                                  {'allowed': [True], 'words': 'x'}])
def test_a_malformed_answer_is_none(host, body):
    ask = host.asker()

    class Reply:
        status = 200
    Reply.body = body
    ask.client.ask = lambda *args, **options: Reply
    assert ask('cos', [{}]) is None


def send(host, profile, *, route=ROUTE, body=None, extra=None):
    raw = packed({'reader': 'cos', 'exchanges': [{}]} if body is None else body)
    headers = request_headers(profile, method='POST', route=route, raw=raw, now=time.time(), version='2',
                              origin=RequestOrigin(INSTALL), kind='question')
    conn = http.client.HTTPConnection('127.0.0.1', host.port, timeout=5)
    conn.request('POST', route, raw, {**headers, **(extra or {})})
    response = conn.getresponse()
    return response.status, response.read()


def test_only_the_tutors_own_key_for_this_host_is_heard(host):
    mine = load_source_caller(host.keys, domain='german', seat='cos', **WHERE)
    assert send(host, mine) == (200, b'{"allowed":[false]}')
    assert send(host, load_source_caller(host.keys, domain='german', seat='mc', **WHERE))[0] == 401
    assert send(host, load_caller_profile(host.keys, actor='cos', domain='german', environment=ENV))[0] == 401
    assert send(host, mine, extra={'X-Forwarded-For': '1.2.3.4'})[0] == 404
    assert send(host, mine, body={'reader': 'owner', 'exchanges': [{}]})[0] == 400
    assert send(host, mine, body={'reader': 'cos', 'exchanges': [{}] * 101})[0] == 400
    assert send(host, mine, body={'reader': 'cos', 'exchanges': [{}], 'x': 1})[0] == 400
    host.registry.replace([load_source_caller(host.keys, domain='portuguese', seat='cos', **WHERE)])
    assert send(host, mine)[0] == 401
    assert host.asker('portuguese')('cos', [{}]) == [False]


def test_a_key_withdrawn_while_the_host_reads_gets_no_answer(host):
    _, item = host.talk(('Eins', 'Zwei'), ('Save that', 'Saved'))

    class Withdrawing(set):
        def __contains__(self, reader):
            host.registry.replace([])
            return True
    host.readers = Withdrawing()
    assert host.ask('cos', [item]) is None


def test_nothing_private_is_logged_or_answered(host, caplog):
    caplog.set_level(logging.DEBUG)
    cid, item = host.talk(('Mein Geheimnis', 'Dein Geheimnis'), ('Save that', 'Saved'))
    mine = load_source_caller(host.keys, domain='german', seat='cos', **WHERE)
    _, said = send(host, mine, body={'reader': 'cos', 'exchanges': [item, dict(item, turns=['x'])]})
    assert said == b'{"allowed":[true,false]}'
    for private in ('Geheimnis', cid, item['conversation_id'], item['turns'][0], mine.secret.hex()):
        assert private not in caplog.text


def test_a_tutor_can_only_name_a_partners_host():
    for seat, good in (('cos', 'minimoi-cos-scheduler'), ('mc', 'minimoi-portal'), ('mc', '10.0.0.5')):
        assert HostEndpoint('german', good, 8769, seat=seat).host == good
    for seat, bad in (('cos', 'minimoi-portal'), ('mc', 'minimoi-cos-scheduler'), ('cos', 'example.com'),
                      ('cos', '8.8.8.8'), ('cos', '169.254.169.254'), ('ea', 'portal'), ('', 'localhost')):
        with pytest.raises(DomainError):
            HostEndpoint('german', bad, 8769, seat=seat)
    partner = KeyProfile('cos-german-staging', 'robert', 'cos', ENV, 'german', frozenset({'german.tutor.read'}),
                         b'k' * 32, installation=INSTALL)
    with pytest.raises(DomainError):
        AskSources(DomainClient(partner, HostEndpoint('german', 'localhost', 1, seat='cos'), version='2'))


def test_master_craftsmans_host_answers_from_his_notes(tmp_path, ledger, serve):
    from minimoi_portal.guild_ui.conversations import ConversationStore
    from minimoi_portal.guild_ui.stores import Author, FloorStores, MASTER_CRAFTSMAN
    owner, keys, folder = names.principal(), tmp_path / 'keys', tmp_path / 'state'
    provision_source_keys(keys, principal=owner, numeric_user_id=71, **WHERE)
    chats = ConversationStore(str(tmp_path / 'chats'), base_floor='shop')
    conv, _ = chats.create(owner, key=uuid4().hex)
    floor = FloorStores(lambda: 'fixture', connect=lambda url: ledger(), floor='shop')
    notes, messages = floor.for_floor(conv['notes_floor']), {}
    for n in range(30):
        key = uuid4().hex
        assert notes.add_note(key, f'Satz {n}', Author(owner, 'owner', 'Owner')).outcome == 'kept'
        assert notes.add_note('reply/' + key, f'Antwort {n}', MASTER_CRAFTSMAN).outcome == 'kept'
        messages[key], messages['reply/' + key] = ('owner', f'Satz {n}'), ('mc', f'Antwort {n}')
    known = bind_messages(folder, [INSTALL, ENV, owner, 'mc', conv['id']], messages)
    ids = [row['id'] for row in known['turns'].values()]
    source = TutorSource(folder, INSTALL, 'mc', McTurns(chats, floor, owner), lambda *a: True, environment=ENV)
    app = Flask(__name__)
    app.register_blueprint(source_blueprint(source, load_source_host_keys(keys, seat='mc', **WHERE), owner_id=71))
    ask = ask_sources_for(keys, domain='german', endpoints={'mc': ('127.0.0.1', serve(app))}, **WHERE)['mc']
    items = [dict(conversation_id=known['conversation'], requesting_turn=ids[-2], turns=ids[2 * n:2 * n + 2])
             for n in range(29)]
    started = time.monotonic()
    assert ask('cos', items) == [True] * 29
    print('seconds for 29 exchanges in PostgreSQL:', round(time.monotonic() - started, 3))
    chats.set_archived(conv['id'], owner, True)
    assert ask('cos', items[:2]) == [False, False]
