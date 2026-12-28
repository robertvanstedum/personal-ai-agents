"""Both partners and both tutors, each in its own process, started by their own start-up code.

Serves CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION v0.1. Each process reads only its own private folder and
talks over local HTTP. All data is made up. The correction service is replaced, and a process here can reach
neither another machine nor a stored key. Both partners validate vocabulary requests through their real tool lists.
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
from uuid import UUID, uuid4

import pytest

from core import names, platform_ids
from core.domain_api.provision import (provision_source_keys, provision_tutor_keys, provision_tutor_rights,
                                       write_private)
from core.domain_operations.partner_startup import FILE, KEYS, STATE
from core.mc_tools import binding
from domains.cos import history
from domains.cos.binding import BindingStore
from partner_tutor_processes import OWNER, TALK
from test_tutor_api import postgres
from test_tutor_runtime import AUTH, DIGEST, _policy, ledger

ENV, INSTALL = os.environ.get('PARTNER_TUTOR_TEST_ENV', 'staging'), 'production'
ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which('node')
NAMES = dict(cos="Chief of Staff", mc="Master Craftsman")
WORDS = dict(german=("Rechnung", "invoice"), portuguese=("fatura", "invoice"))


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
                'cos': ['127.0.0.1', self.ports['cos-tools']], 'mc': ['127.0.0.1', self.ports['mc']]}))
        for seat in ('cos', 'mc'):
            folder = self.folder(seat + '-keys')
            give(folder.name, 'callers/' + seat, 'source-hosts/' + seat)
            write_private(folder / FILE, dict(where, seat=seat, owner_id=71, other_partner_may_read=True, tutors={
                language: ['127.0.0.1', self.ports[language]] for language in ('german', 'portuguese')}))
        shutil.rmtree(made)

    def clean_environ(self):
        return dict(PATH=os.environ['PATH'], HOME=str(self.folder('home')), LC_ALL='en_US.UTF-8', TMPDIR=str(self.folder('tmp')),
                     PYTHONPATH=':'.join(
                         str(p) for p in (ROOT, ROOT / 'tests', ROOT / 'domains/german', ROOT / 'domains/portuguese')), PYTHONDONTWRITEBYTECODE='1', FLASK_SECRET='synthetic',
                     PYTHON_KEYRING_BACKEND='keyring.backends.null.Keyring', AWS_EC2_METADATA_DISABLED='true',
                     MINIMOI_ROLE='standby', MINIMOI_ENV=ENV, DISABLE_TELEGRAM_POLL='1', COS_BACKGROUND_JOBS='0',
                     DATABASE_URL=self.dsn, MINIMOI_LIMITS_DIR=str(self.folder('limits')))

    def start(self, name, role, cfg, environ):
        cfg = dict(cfg, port=self.ports[name], dsn=self.dsn)
        code = f'import json, sys, partner_tutor_processes as t; t.isolate(); t.{role}(json.loads(sys.argv[1]))'
        self.logs[name] = self.root / (name + '.log')
        with self.logs[name].open('w') as log:
            self.children[name] = subprocess.Popen([sys.executable, '-c', code, json.dumps(cfg)], cwd=ROOT,
                                                   env={**self.clean_environ(), **environ}, stdout=log, stderr=subprocess.STDOUT)

    def wait(self, name):
        until = time.monotonic() + 40
        while 'READY' not in self.logs[name].read_text():
            assert self.children[name].poll() is None and time.monotonic() < until, self.logs[name].read_text()[-3000:]
            time.sleep(0.05)

    def start_tutor(self, language):
        data = self.folder(language + '-data')
        self.start(language, 'tutor_process', dict(language=language, hold=str(self.folder(language + '-correction') / 'hold'),
                                                   calls=str(self.folder(language + '-correction') / 'calls')),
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
        calls = self.root / (language + '-correction') / 'calls'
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
            arguments = dict(operation=operation, language=self.language, **fields)
            if not NODE:                # the staging trial's driver has no Node, so the plugins are not part of that trial
                return _post(port, f'/internal/{self.seat}/v1/tools/{tool}', {'arguments': arguments}, headers)
            # Through the partner's own plugin, as a live model's call goes. A call refused there never reaches the host.
            told = dict(seat=self.seat, port=port, token=AUTH['Authorization'].removeprefix('Bearer '), agent=agent,
                        session=headers[prefix + 'Session'], run=run, instance=self.on.instance, tool=tool,
                        call=headers[prefix + 'Tool-Call'], arguments=arguments)
            done = subprocess.run([NODE, str(ROOT / 'tests/partner_tutor_plugin_call.mjs')], input=json.dumps(told),
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done.stderr[-2000:]
            return json.loads(done.stdout)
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
def test_chief_of_staff_finds_and_opens_while_her_own_server_is_held_by_a_spoken_turn(running, language):
    said, _ = TALK[language]
    subject = 'the ' + uuid4().hex[:8] + ' draft'
    saved = Talk(running, 'cos', language).ask(f'Save this for {subject}: {said}')('save', turn_quotes=[said], reason_quote=subject)
    assert saved['status'] == 'done', saved
    held = threading.Thread(target=lambda: _post(running.ports['cos'], '/internal/test/spoken/3', {}))
    held.start()
    try:
        time.sleep(0.3)
        use = Talk(running, 'cos', language).ask(f'What did I save for {subject}?')
        match, = use('find', query_quote=subject)['data']['matches']
        opened = use('open', reference=match['reference'])['data']['exchange']
        assert said in opened['turns'][0]['text'] and held.is_alive()
    finally:
        held.join()


@every
@both
def test_stop_during_a_correction(running, seat, language):
    said, better = TALK[language]
    subject = 'the ' + uuid4().hex[:8] + ' draft'
    talk, before, answer = Talk(running, seat, language), running.reviews(language), []
    talk.say(said, 'Nearly.')
    use, hold = talk.ask(f'Save my sentence for {subject}, have the tutor correct it.'), running.root / (language + '-correction') / 'hold'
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
    assert answer[0]['status'] == 'done' and answer[0]['code'] == 'saved_turn_ended' and not answer[0]['data'] and better not in json.dumps(answer), answer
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


@every
@both
def test_owner_takes_back_one_save(running, seat, language):
    """A receipt belongs to the owner. Withdrawal removes just that exchange for both partners."""
    import re
    from urllib.parse import urlencode

    subject = 'the ' + uuid4().hex[:8] + ' draft'
    said = TALK[language][0]
    talk = Talk(running, seat, language)
    talk.say(said, 'Nearly.')
    saved = talk.ask(f'Save that for {subject}.')('save', turn_quotes=[said], reason_quote=subject)
    reference = saved['data']['reference']

    def page(user, form=None, status=200):
        with closing(http.client.HTTPConnection('127.0.0.1', running.ports[language], timeout=10)) as conn:
            headers = {'X-Minimoi-Auth-Id': user, 'Content-Type': 'application/x-www-form-urlencoded'}
            conn.request('POST' if form else 'GET', '/partner-saves', urlencode(form or {}), headers)
            answer = conn.getresponse()
            text = answer.read().decode()
            assert answer.status == status, (answer.status, text[:250])
            if status == 200:
                assert 'no-store' in answer.getheader('Cache-Control')
            return text

    assert subject not in page('72', status=404)
    article, = [part for part in page(OWNER).split('</article>') if subject in part]
    assert NAMES[seat] in article and said in article
    token = re.search('name="token" value="([^"]+)"', article)[1]
    form = dict(token=token, confirm='yes')
    page('72', form, 404)
    page(OWNER, dict(token=token), 400)
    page(OWNER, dict(form, token=token + 'x'), 403)
    assert subject in page(OWNER)
    withdrawn = page(OWNER, form)
    assert subject not in withdrawn and 'Save withdrawn' in withdrawn
    page(OWNER, form, 409)
    for reader in (seat, other(seat)):
        use = Talk(running, reader, language).ask(f'What did I save for {subject}?')
        assert use('find', query_quote=subject)['data'] == {'message': 'Not found, or not available to you.'}
        assert use('open', reference=reference)['data'] == {'message': 'Not found, or not available to you.'}


NEW_WORDS = dict(german=("Praxis", "practice, real use; a doctor's office", "In der Praxis ist das anders."),
                 portuguese=("prática", "practice, real use", "Na prática é diferente."))


def _page(running, language, path='/partner-saves', form=None):
    from urllib.parse import urlencode
    with closing(http.client.HTTPConnection('127.0.0.1', running.ports[language], timeout=10)) as conn:
        conn.request('POST' if form else 'GET', path, urlencode(form or {}),
                     {'X-Minimoi-Auth-Id': OWNER, 'Content-Type': 'application/x-www-form-urlencoded'})
        answer = conn.getresponse()
        text = answer.read().decode()
        assert answer.status == 200, (answer.status, text[:250])
        return text


@every
@both
def test_the_owner_has_a_word_added_and_takes_it_back(running, seat, language):
    """The owner's own case: "Can you send Praxis to store as a vocabulary word for me in German domain"."""
    import re
    word, meaning, example = NEW_WORDS[language]
    talk = Talk(running, seat, language)
    talk.say('What is the difference between a drill and real use?', f'Real use is {word}. A drill is an exercise.')
    asked = f'Can you send {word} to store as a vocabulary word for me in {language.capitalize()} domain'
    use = talk.ask(asked)
    assert use('word', word_quote=word)['data']['matches'] == []
    fields = dict(turn_quotes=[asked], word_quote=word, word_meaning=meaning, word_example=example)
    saved = use('save', **fields)
    assert saved['status'] == 'done' and saved['data']['word'] == dict(text=word, outcome='added'), saved
    assert 'Partner saves page' in saved['message'] and saved['data']['saved']['word_meaning'] == meaning
    again = use('save', **fields)
    assert again['data']['reference'] == saved['data']['reference'] and again['data']['word']['outcome'] == 'added'
    found = use('word', word_quote=word)['data']['matches']
    assert [(row[language], row['english']) for row in found] == [(word, meaning)]
    shown = _page(running, language, '/woerter' if language == 'german' else '/palavras')
    assert word in shown and example in shown and NAMES[seat] in shown and 'partner:' not in shown

    # The other partner finds it there, changes nothing and has nothing to take back.
    second = Talk(running, other(seat), language).ask(f'Please add {word.upper()} to my words')(
        'save', turn_quotes=['Please add'], word_quote=word.upper(), word_meaning='something else')
    assert second['status'] == 'done' and second['data']['word']['outcome'] == 'already_there' and 'left as it was' in second['message'], second

    def undo(phrase):
        article, = [part for part in _page(running, language).split('</article>') if phrase in part]
        return _page(running, language, form=dict(token=re.search('name="token" value="([^"]+)"', article)[1], confirm='yes'))
    undo(f'Please add {word.upper()} to')
    use = talk.ask(f'Is {word} still there?')           # a partner has five tutor calls for one message
    assert len(use('word', word_quote=word)['data']['matches']) == 1
    undo('Can you send')
    assert use('word', word_quote=word)['data']['matches'] == []


@every
def test_a_word_needs_the_chat_and_a_meaning(running, language):
    word = NEW_WORDS[language][0]
    use = Talk(running, 'cos', language).ask(f'Add {word} please')
    assert use('save', turn_quotes=['Add'], word_quote='Haus', word_meaning='house')['code'] == 'word_not_found'
    assert use('save', turn_quotes=['Add'], word_quote=word)['code'] == 'word_incomplete'
    assert use('save', turn_quotes=['Add'], word_quote=word, word_meaning='two\nlines')['code'] == 'word_invalid'
    assert use('word', word_quote=word)['data']['matches'] == []


# What live models sent on staging on 28 December, letter for letter, with the made-up chats they answered.
ASKED = 'Can you send Praxis to store as a vocabulary word for me in German domain'
LIVE = dict(
    cos=([('What is a common word for practice auf Deutsch?',
           '**Übung** means “practice” as a noun; **üben** means “to practice.”\n\n“I practice German” → **Ich übe Deutsch.**'),
          ('when do you use Praxis versus Übung?',
           '**Praxis** is practice as **real-world application or experience**: *In der Praxis ist es schwieriger* — '
           '“In practice, it’s harder.”'),
          ('Wir machen mehr Praxis als Übung.', 'Kleine Korrektur: **„Wir machen mehr Praxis“** klingt unnatürlich.')],
         dict(turn_quotes=[ASKED], word_quote='Praxis',
              word_meaning='practice; real-world application or practical experience (also a doctor’s office)',
              word_example='In der Praxis ist es schwieriger.')),
    mc=([('What is a common word for practice auf Deutsch?', '**Übung** is a common word for “practice.”'),
         ('when do you use Praxis versus Übung?', '**Praxis** means practical, real-world experience: *In der Praxis ist es anders*.'),
         ('Wir machen mehr Praxis als Übung.', 'Natürlicher wäre: **„Wir machen mehr praktische Arbeit als Übungen.“**')],
        dict(turn_quotes=[ASKED], word_quote='Praxis',
             word_meaning='practical experience; real-world application (as opposed to theory)',
             word_example='In der Praxis ist es anders.')))


@both
def test_the_calls_live_models_made_add_the_word(running, seat):
    chat, fields = LIVE[seat]
    talk = Talk(running, seat, 'german')
    for said, reply in chat:
        talk.say(said, reply)
    use = talk.ask(ASKED)
    # Grok chose the look-up with the fields of a save. It is told which operation adds a word.
    if seat == 'cos':
        wrong = use('word', **fields)
        assert wrong['status'] == 'refused' and (not NODE or 'use operation save' in wrong['message']), wrong
    saved = use('save', **fields)
    assert saved['status'] == 'done' and saved['data']['word'] == dict(text='Praxis', outcome='added'), saved
    row, = use('word', word_quote='Praxis')['data']['matches']
    assert row['english'] == fields['word_meaning']
    import re
    article, = [part for part in _page(running, 'german').split('</article>') if fields['word_example'] in part]
    _page(running, 'german', form=dict(token=re.search('name="token" value="([^"]+)"', article)[1], confirm='yes'))
    assert use('word', word_quote='Praxis')['data']['matches'] == []


def test_every_field_a_save_may_carry_is_let_through_by_both_plugins():
    """The host, the two tool lists and the two plugins each name the fields. One that lags refuses a correct call."""
    from core.domain_operations.owner_choice import _FIELDS
    from core.mc_tools.catalogue import TOOLS
    import re
    needed, more = _FIELDS['save']
    fields = (needed | more) - {'language'}
    assert set(TOOLS['minimoi_tutor_save']['parameters']['properties']) == fields | {'operation', 'language'}
    for plugin in ('docker/cos-agent-a/plugins/cos-bound', 'services/mc_operations/plugins/minimoi-tools'):
        listed, = re.findall(r"save:\[([^\]]+)\]", (ROOT / plugin / 'index.mjs').read_text())
        assert set(re.findall(r"'(\w+)'", listed)) == fields, plugin
