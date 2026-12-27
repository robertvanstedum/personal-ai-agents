"""Both partners and both tutors, each in its own process, started by their own start-up code.

Serves CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION v0.1. Each process reads only its own private folder and
talks over local HTTP. All data is made up. The correction service is replaced, and a process here can reach
neither another machine nor a stored key. One thing is a stand-in: Master Craftsman's tool list does not
carry the word field yet, so his process accepts it here.
"""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from core import names, platform_ids
from core.domain_api.provision import (provision_source_keys, provision_tutor_keys, provision_tutor_rights,
                                       write_private)
from core.domain_operations.partner_startup import FILE, KEYS, STATE
from core.mc_tools import binding
from domains.cos import history
from domains.cos.binding import BindingStore
from test_tutor_api import postgres
from test_tutor_runtime import AUTH, DIGEST, _policy, ledger

ENV, INSTALL, OWNER = 'staging', 'production', '71'
ROOT = Path(__file__).resolve().parents[1]
NAMES = dict(cos="Chief of Staff", mc="Master Craftsman")
TALK = dict(german=("Ich nehme die Kosten im Kauf", "Ich nehme die Kosten in Kauf"),
            portuguese=("Precisamos levar em conta os custo", "Precisamos levar em conta os custos"))
WORDS = dict(german=("Rechnung", "invoice"), portuguese=("fatura", "invoice"))


# ── the four processes ──

def _isolate():
    """No other machine and no stored key, whatever a module tries while it loads."""
    resolve = socket.getaddrinfo

    def local(host, *args, **options):
        if host not in ('127.0.0.1', 'localhost'):
            raise OSError('not reachable in this test')
        return resolve(host, *args, **options)
    socket.getaddrinfo = local


def _serve(app, port):
    from werkzeug.serving import make_server
    server = make_server('127.0.0.1', port, app, threaded=True)
    print('READY', flush=True)
    server.serve_forever()


def tutor_process(cfg):
    import core.get_secret as secrets_module

    def no_secret(*args, **options):
        raise RuntimeError('offline')
    secrets_module.get_secret = no_secret
    import psycopg2
    if cfg['language'] == 'german':
        from domains.german import html_server as server
        from domains.german.providers import review_router as router
        import german_domain
        german_domain._publish_activity = lambda: None
    else:
        from domains.portuguese import html_server as server, review_router as router
        server._publish_activity = lambda: None
        server._db_conn = lambda: psycopg2.connect(cfg['dsn'])
    said, better = TALK[cfg['language']]
    raw = json.dumps(dict(overall_summary='Clear.', strengths=['Good verb.'],
                          errors=[dict(original=said, correction=better, explanation='Made up.')]))
    hold, calls = Path(cfg['hold']), Path(cfg['calls'])

    def review(*args, **options):
        with calls.open('a') as stream:
            stream.write('x')
        while hold.exists():
            time.sleep(0.02)
        return {'feedback': router._parse_feedback(raw)}
    router._review_claude = review
    assert server.install_partner_tutor(server.app.config.get('PARTNER_TUTOR'))
    # A tutor answers nothing for its first half minute. Only that wait is skipped here.
    lock, began = server.app.extensions['partner_tutor'].lock, time.monotonic()
    lock.monotonic = lambda ready=lock.ready_at: ready + time.monotonic() - began
    _serve(server.app, cfg['port'])


def cos_process(cfg):
    import domains.cos.chief_of_staff as cos      # loading it runs the scheduler's own start-up
    assert cos._bindings is not None and cos._bindings.on_stop is not None

    @cos.app.post('/internal/test/stop/<turn>')
    def stop(turn):
        cos._stop_history_turn(turn)
        return {}
    _serve(cos.app, cfg['port'])


def mc_process(cfg):
    from flask import Flask, request
    from core.mc_tools import catalogue
    from minimoi_portal.guild_ui import mc_tools_wiring as wiring
    from minimoi_portal.guild_ui.stores import FloorStores
    real = catalogue.validate
    catalogue.validate = lambda name, args: (
        dict(args) if args.get('operation') == 'word' and set(args) == {'operation', 'language', 'word_quote'}
        else real(name, args))
    app = Flask('portal')
    app.extensions['guild'] = {'feature_environ': os.environ}
    services = SimpleNamespace(
        mc=SimpleNamespace(kind='openclaw', chat_model='openclaw/mc-chat', session_user=str),
        store=SimpleNamespace(folder=cfg['chats'], path=cfg['chats'] + '/queue'),
        floor=FloorStores(lambda: cfg['dsn'], floor='shop'))
    assert wiring.attach(app, 'guild', services) is not None and wiring._TUTOR_STOPS

    @app.post('/internal/test/stop')
    def stop():
        claim = SimpleNamespace(**request.get_json())
        turn = wiring.binder(services, SimpleNamespace(claim=claim), environ=os.environ, principal=OWNER,
                             conversation_id='c', note_id='n', session_conversation_id='c')
        return {'result': turn.revoke()}
    _serve(app, cfg['port'])


# ── the installation ──

def _free_ports(count):
    held = [socket.socket() for _ in range(count)]
    try:
        for one in held:
            one.bind(('127.0.0.1', 0))
        return [one.getsockname()[1] for one in held]
    finally:
        for one in held:
            one.close()


def _post(port, path, body, headers=None):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=30)) as conn:
        conn.request('POST', path, json.dumps(body), {'Content-Type': 'application/json', **(headers or {})})
        answer = conn.getresponse()
        raw = answer.read()
        assert answer.status == 200, (answer.status, raw)
        return json.loads(raw)


class Installation:
    def __init__(self, root, connect):
        self.root, self.connect, self.children, self.logs = root, connect, {}, {}
        with closing(connect()) as conn:
            self.dsn = f"host={conn.get_dsn_parameters()['host']} port=5432 dbname=postgres user=fixture"
        self.ports = dict(zip(('german', 'portuguese', 'cos', 'mc', 'cos-tools', 'mc-tools'), _free_ports(6)))
        self.seed()
        self.keys()
        for language in ('german', 'portuguese'):
            self.start_tutor(language)
        self.start_cos()
        self.start_mc()
        for name in list(self.children):
            self.wait(name)
        self.instance = uuid4().hex
        for seat in ('cos', 'mc'):
            _post(self.ports[seat + '-tools'], f'/internal/{seat}/v1/instance', {'instance': self.instance}, AUTH)

    def folder(self, *parts):
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        return path

    def seed(self):
        from minimoi_portal.guild_ui.conversations import ConversationStore
        from minimoi_portal.guild_ui.stores import FloorStores
        self.cos = history.History(self.folder('cos-history'), ENV)
        chats = ConversationStore(str(self.folder('mc-chats')), base_floor='shop')
        self.floor = FloorStores(lambda: self.dsn, floor='shop')
        self.chats = chats
        write_private(self.folder('german-data', 'config') / 'phrasebook.json', dict(phrases=[
            dict(id='1', german=WORDS['german'][0], english=WORDS['german'][1], user=OWNER, status='library'),
            dict(id='2', german='Geheimwort', english='other owner', user='72', status='library')]))
        with closing(self.connect()) as conn, conn, conn.cursor() as cur:
            cur.execute('INSERT INTO portuguese.vocabulary (user_id,portuguese,english,status) VALUES '
                        "(71,%s,%s,'biblioteca'),(72,'segredo','other owner','biblioteca')", WORDS['portuguese'])

    def keys(self):
        """Every key is made in one place, then each process gets a folder with only its own."""
        made = self.folder('all-keys')
        where = dict(environment=ENV, installation=INSTALL)
        for make in (provision_tutor_keys, provision_source_keys):
            make(made, principal=names.principal(), numeric_user_id=71, **where)
        provision_tutor_rights(made, expires_at=time.time() + 900, **where)

        def give(name, *parts):
            for part in parts:
                shutil.copytree(made / part, self.root / name / part, copy_function=shutil.copy2)
        for language in ('german', 'portuguese'):
            folder = self.folder(language + '-keys')
            give(folder.name, 'receivers/' + language, 'rights/' + language, 'source-callers/' + language)
            write_private(folder / 'tutor.json', dict(where, language=language, owner_id=71, model='claude', hosts={
                seat: ['127.0.0.1', self.ports[seat]] for seat in ('cos', 'mc')}))
        for seat in ('cos', 'mc'):
            folder = self.folder(seat + '-keys')
            give(folder.name, 'callers/' + seat, 'source-hosts/' + seat)
            write_private(folder / FILE, dict(where, seat=seat, owner_id=71, other_partner_may_read=True, tutors={
                language: ['127.0.0.1', self.ports[language]] for language in ('german', 'portuguese')}))
        shutil.rmtree(made)

    def start(self, name, role, cfg, environ):
        cfg = dict(cfg, port=self.ports[name], dsn=self.dsn)
        clean = dict(PATH=os.environ['PATH'], HOME=str(self.folder('home')), LC_ALL='en_US.UTF-8', TMPDIR=str(self.folder('tmp')),
                     PYTHONPATH=':'.join(
                         str(p) for p in (ROOT, ROOT / 'tests', ROOT / 'domains/german', ROOT / 'domains/portuguese')), PYTHONDONTWRITEBYTECODE='1', FLASK_SECRET='synthetic',
                     PYTHON_KEYRING_BACKEND='keyring.backends.null.Keyring', AWS_EC2_METADATA_DISABLED='true',
                     MINIMOI_ROLE='standby', MINIMOI_ENV=ENV, DISABLE_TELEGRAM_POLL='1', COS_BACKGROUND_JOBS='0',
                     DATABASE_URL=self.dsn, MINIMOI_LIMITS_DIR=str(self.folder('limits')))
        code = f'import json, sys, test_partner_tutor_end_to_end as t; t._isolate(); t.{role}(json.loads(sys.argv[1]))'
        self.logs[name] = self.root / (name + '.log')
        with self.logs[name].open('w') as log:
            self.children[name] = subprocess.Popen([sys.executable, '-c', code, json.dumps(cfg)], cwd=ROOT,
                                                   env={**clean, **environ}, stdout=log, stderr=subprocess.STDOUT)

    def wait(self, name):
        until = time.monotonic() + 40
        while 'READY' not in self.logs[name].read_text():
            assert self.children[name].poll() is None and time.monotonic() < until, self.logs[name].read_text()[-3000:]
            time.sleep(0.05)

    def start_tutor(self, language):
        data = self.folder(language + '-data')
        self.start(language, 'tutor_process', dict(language=language, hold=str(self.root / (language + '.hold')),
                                                   calls=str(self.root / (language + '.calls'))),
                   dict(MINIMOI_TUTOR_DIR=str(self.root / (language + '-keys')), GERMAN_STATE_DIR=str(data),
                        PORTUGUESE_DATA_DIR=str(data)))

    def partner_environ(self, seat):
        return {KEYS: str(self.root / (seat + '-keys')), STATE: str(self.folder(seat + '-state'))}

    def start_cos(self):
        self.start('cos', 'cos_process', {}, dict(
            self.partner_environ('cos'), COS_BACKEND_TYPE='openclaw', COS_STORE_ENVIRONMENT=ENV,
            COS_CONVERSATIONS_DIR=str(self.root / 'cos-history'), COS_STORE_DIR=str(self.folder('cos-store')),
            COS_TOOL_BINDINGS_FILE=str(self.folder('cos-bindings') / 'live.db'), COS_TOOL_LISTENER_HOST='127.0.0.1',
            COS_TOOL_LISTENER_PORT=str(self.ports['cos-tools']), COS_TOOL_LISTENER_TOKEN_SHA256=DIGEST,
            COS_REMINDERS_DIR=str(self.folder('reminders'))))

    def start_mc(self):
        folder = self.folder('mc-policy')
        self.policy = _policy(folder, False)
        self.start('mc', 'mc_process', dict(chats=str(self.root / 'mc-chats')), dict(
            self.partner_environ('mc'), MINIMOI_MC_TOOLS='1', MINIMOI_MC_TOOLS_ENV=ENV, MINIMOI_MC_TOOLS_PRINCIPAL=OWNER,
            MINIMOI_MC_TURN_LEDGER='1', MINIMOI_MC_TOOLS_TOKEN_SHA256=DIGEST, MINIMOI_MC_TOOLS_BIND='127.0.0.1',
            MINIMOI_MC_TOOLS_PORT=str(self.ports['mc-tools']), MINIMOI_MC_TOOLS_RUNTIME_ISOLATED='1',
            MINIMOI_MC_POLICY_FILE=str(folder / 'policy'), MINIMOI_MC_POLICY_AUTHORITY_FILE=str(folder / 'authority')))

    def stop(self):
        for child in self.children.values():
            child.send_signal(signal.SIGCONT)
            child.terminate()
        for child in self.children.values():
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()

    def reviews(self, language):
        calls = self.root / (language + '.calls')
        return len(calls.read_text()) if calls.exists() else 0


@pytest.fixture(scope='module')
def running(tmp_path_factory, ledger):
    made = None
    with pytest.MonkeyPatch.context() as local:
        local.setattr(history.push_raise, 'reply_saved', lambda *a: None)
        made = Installation.__new__(Installation)
        try:
            made.children = {}
            made.__init__(tmp_path_factory.mktemp('installation'), ledger)
            yield made
        finally:
            made.stop()


class Talk:
    """One conversation of the owner with one partner about one language."""

    def __init__(self, running, seat, language):
        from minimoi_portal.guild_ui.stores import Author
        self.on, self.seat, self.language = running, seat, language
        self.author = Author(OWNER, 'owner', 'Owner')
        if seat == 'cos':
            self.id = running.cos.create('Tutor test')['conversation_id']
        else:
            conv, _ = running.chats.create(OWNER, key=uuid4().hex)
            self.id, self.notes = conv['id'], running.floor.for_floor(conv['notes_floor'])

    def say(self, text, reply=None):
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
        key = 't-' + uuid4().hex
        if self.seat == 'cos':
            self.on.cos.begin(dict(schema='minimoi.cos.send/1', conversation_id=self.id, turn_id=key, text=text, channel='web'))
            if reply:
                self.on.cos.answer(self.id, key, reply)
        else:
            assert self.notes.add_note(key, text, self.author).outcome == 'kept'
            if reply:
                assert self.notes.add_note('reply/' + key, reply, MASTER_CRAFTSMAN).outcome == 'kept'
        return key

    def ask(self, text):
        """The owner's message as a live turn. Returns the partner's tool for that turn, and its Stop."""
        key, run = self.say(text), 'chatcmpl_' + str(uuid4())
        if self.seat == 'cos':
            user, agent, prefix, port = 'cos-confer:' + '0' * 32, 'cos-agent-a', 'X-CoS-', self.on.ports['cos-tools']
            bindings, turn = BindingStore(self.on.root / 'cos-bindings/live.db', ENV), str(UUID(key[2:]))
            session = history.backend_session(self.id)
            assert bindings.record(turn, principal=OWNER, origin='owner', scope='owner', audience=session,
                                   agent_entry=agent, session_user=user, lifetime_s=600, owner_request_id=str(uuid4()),
                                   supersession_key=f'{ENV}:owner:{session}',
                                   source_ref=dict(conversation_id=self.id, turn_id=key))
            assert bindings.attach_run(turn, run)

            def stop():
                _post(self.on.ports['cos'], '/internal/test/stop/' + key, {})
        else:
            user, agent, prefix, port = 'guild-mc:' + '0' * 32, 'mc-chat', 'X-MC-', self.on.ports['mc-tools']
            with closing(self.on.connect()) as conn, conn, conn.cursor() as cur:
                cur.execute('SELECT epoch::text FROM guild.mc_tool_portal_epoch WHERE environment=%s', (ENV,))
                epoch, = cur.fetchone()
                cur.execute("UPDATE guild.mc_turn_ledger SET state='answered', claim_token=NULL, lease_until=NULL")
                cur.execute("""INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id,
                    turn_request_id, kind, state, claim_token, claim_generation, lease_until) VALUES
                    (%s,%s,%s,%s,'typed','claimed','fixture',1, now() + interval '120 seconds') RETURNING id""",
                            (OWNER, self.id, key, 'note-' + key))
                number, = cur.fetchone()
                assert binding.record(conn, ledger_id=number, claim_generation=1, principal=OWNER,
                                      conversation_id=self.id, note_request_id=key, session_user=user,
                                      runtime_agent=agent, environment=ENV, portal_epoch=epoch)
                assert binding.attach_run(conn, ledger_id=number, claim_generation=1, run_id=run, environment=ENV)

            def stop():
                said = _post(self.on.ports['mc'], '/internal/test/stop', dict(ledger_id=number, generation=1))
                assert said == {'result': 'revoked'}

        def use(operation, **fields):
            tool = 'cos_tutor' if self.seat == 'cos' else 'minimoi_tutor_' + ('save' if operation == 'save' else 'read')
            headers = {**AUTH, prefix + 'Session': f'agent:{agent}:openai-user:{user}', prefix + 'Agent': agent,
                       prefix + 'Run': run, prefix + 'Instance': self.on.instance, prefix + 'Tool-Call': 'call-' + uuid4().hex}
            return _post(port, f'/internal/{self.seat}/v1/tools/{tool}',
                         {'arguments': dict(operation=operation, language=self.language, **fields)}, headers)
        use.stop = stop
        return use


def other(seat):
    return 'mc' if seat == 'cos' else 'cos'


# The seat changes least often, so one language's cases use both partners' processes.
every = pytest.mark.parametrize('language', ['german', 'portuguese'])
both = pytest.mark.parametrize('seat', ['cos', 'mc'])


@every
@both
def test_save_find_and_open(running, seat, language):
    said, better = TALK[language]
    subject = 'the ' + uuid4().hex[:8] + ' draft'
    talk, before = Talk(running, seat, language), running.reviews(language)
    talk.say(said, 'Nearly.')
    saved = talk.ask(f'Save my sentence for {subject} and have the tutor correct it.')(
        'save', turn_quotes=[said, 'Nearly.'], reason_quote=subject, correction_quote='have the tutor correct it')
    assert saved['status'] == 'done', saved
    assert saved['data']['feedback']['corrections'][0]['correction'] == better
    assert running.reviews(language) == before + 1
    for reader in (seat, other(seat)):
        use = Talk(running, reader, language).ask(f'What did I save for {subject}?')
        found = use('find', query_quote=subject)
        assert [row['reference'] for row in found['data']['matches']] == [saved['data']['reference']], found
        opened = use('open', reference=saved['data']['reference'])['data']['exchange']
        assert [turn['text'] for turn in opened['turns']] == [said, 'Nearly.']
        assert opened['feedback']['corrections'][0]['correction'] == better


@every
@both
def test_stop_during_a_correction(running, seat, language):
    said, better = TALK[language]
    subject = 'the ' + uuid4().hex[:8] + ' draft'
    talk, before, answer = Talk(running, seat, language), running.reviews(language), []
    talk.say(said, 'Nearly.')
    use, hold = talk.ask(f'Save my sentence for {subject}, have the tutor correct it.'), running.root / (language + '.hold')
    hold.touch()
    try:
        work = threading.Thread(target=lambda: answer.append(use(
            'save', turn_quotes=[said], reason_quote=subject, correction_quote='have the tutor correct it')))
        work.start()
        until = time.monotonic() + 10
        while running.reviews(language) == before:
            assert time.monotonic() < until and not answer, answer
            time.sleep(0.02)
        started = time.monotonic()
        use.stop()
        assert time.monotonic() - started < 2
        time.sleep(0.5)                 # the note reaches the tutor while its correction still runs
    finally:
        hold.unlink()
        work.join(15)
    assert answer[0]['status'] == 'unknown' and not answer[0]['data'] and better not in json.dumps(answer), answer
    assert use('find', query_quote=subject)['status'] == 'refused'
    # The save stands. Its correction was never attached.
    ask = Talk(running, seat, language).ask(f'What did I save for {subject}?')
    match, = ask('find', query_quote=subject)['data']['matches']
    opened = ask('open', reference=match['reference'])['data']['exchange']
    assert opened['review'] == 'stopped' and not opened.get('feedback')


@every
@both
def test_a_silent_host_is_named(running, seat, language):
    subject = 'the ' + uuid4().hex[:8] + ' draft'
    refs = {}
    for writer in (seat, other(seat)):
        talk = Talk(running, writer, language)
        talk.say(TALK[language][0], 'Nearly.')
        refs[writer] = talk.ask(f'Save that for {subject}.')(
            'save', turn_quotes=[TALK[language][0]], reason_quote=subject)['data']['reference']
    use = Talk(running, seat, language).ask(f'What did I save for {subject}?')
    silent = running.children[other(seat)]
    silent.send_signal(signal.SIGSTOP)
    try:
        found = use('find', query_quote=subject)
        assert [row['reference'] for row in found['data']['matches']] == [refs[seat]], found
        assert NAMES[other(seat)] + "'s saves cannot be checked right now." in found['message']
        real = use('open', reference=refs[other(seat)])
        invented = use('open', reference=dict(refs[other(seat)], platform_id=platform_ids.make('exc')))
        assert real == invented and 'exchange' not in real['data']
    finally:
        silent.send_signal(signal.SIGCONT)
    found = use('find', query_quote=subject)
    assert len(found['data']['matches']) == 2 and 'cannot be checked' not in found['message']


@every
@both
def test_a_word_from_his_list(running, seat, language):
    word, english = WORDS[language]
    use = Talk(running, seat, language).ask(f"Are '{word}', 'Geheimwort', 'segredo' or 'xyz' in my list?")
    found = use('word', word_quote=word)
    assert found['status'] == 'done', found
    assert [(row[language], row['english']) for row in found['data']['matches']] == [(word, english)]
    for missing in ('Geheimwort', 'segredo', 'xyz'):
        said = use('word', word_quote=missing)
        assert said['message'] == 'Not found, or not available to you.' and said['data']['matches'] == []
    assert use('word', word_quote='Quittung')['code'] == 'not_his_words'


def test_each_process_has_only_its_own_keys(running):
    held = {name: {str(p.relative_to(running.root / (name + '-keys')).parent) for p in
                   (running.root / (name + '-keys')).rglob('*.json')} for name in ('german', 'portuguese', 'cos', 'mc')}
    for seat in ('cos', 'mc'):
        assert held[seat] == {'.', 'callers/' + seat, f'source-hosts/{seat}/{INSTALL}/{ENV}'}
    for language in ('german', 'portuguese'):
        assert not any(part.startswith(('callers', 'source-hosts')) for part in held[language])
    for name, log in running.logs.items():
        text = log.read_text()
        assert 'draft' not in text and TALK['german'][0] not in text and WORDS['german'][0] not in text, name
