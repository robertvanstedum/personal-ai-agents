"""What a partner sends becomes the owner's own choice, and only that reaches a tutor.

DESIGN_CLAUDE_CHAT_PARTNER_PERMISSION v0.2 section 3, cases 1, 3, 4, 10, 11, 14, 15 and 16. Real native stores,
real bindings, the real listener of each partner and the real tutor, over local HTTP. Case 2 is here too. Turns carry the ids the
running hosts use: the portal's number for the owner and the conversation's own session.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from functools import partial
import json
import socket
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from flask import Flask
import pytest
from werkzeug.serving import make_server

from core import names, platform_ids
from core.domain_api.client import DomainClient, Endpoint, NotApplied
from core.domain_api.contract import DomainError
from core.domain_api.provision import load_source_host_keys, provision_source_keys
from core.domain_api.source_client import ask_sources_for
from core.domain_operations import tutor_api
from core.domain_operations.owner_choice import OwnerChoices, cos_recent, mc_recent
from core.domain_operations.partner_access import NotOwnersTurn, PartnerAccess, cos_turn, mc_turn
from core.domain_operations.partner_tutor import PartnerTutor
from core.domain_operations.source_answer import source_blueprint
from core.domain_operations.stop_sender import StopSender
from core.domain_operations.tutor_sources import CosTurns, McTurns, TutorSource
from core.mc_tools import binding as mc_binding
from domains.cos import history
from domains.cos.binding import Binding, BindingStore
from minimoi_portal.guild_ui.conversations import ConversationStore
from minimoi_portal.guild_ui.mc_tools_wiring import proposal_shower
from minimoi_portal.guild_ui.stores import Author, FloorStores, GUILD_PLATFORM, MASTER_CRAFTSMAN
import test_tutor_runtime
from test_tutor_api import postgres, signed
from test_tutor_runtime import TEST_ENV, _runtime, ledger
from test_tutor_sessions import tutor
from test_word_text import _seed as seed_words

OWNER = '71'        # the portal's id for the owner, not the installation's name for him
ASK = 'Save my sentence for the supplier draft, and have the tutor correct it.'
WHY, CORRECT = 'the supplier draft', 'have the tutor correct it'
CANNOT = "'s saves cannot be checked right now."
# These run with a disposable PostgreSQL for Master Craftsman's side.
pytestmark = pytest.mark.parametrize('signed', [{'hosts': True}], indirect=True)


class World:
    """Both partners' hosts and one tutor, each on its own port."""

    def __init__(self, tmp_path, monkeypatch, signed, tutor, ledger):
        self.root, self.connect = tmp_path, ledger
        self.client, _, _, _, self.app, _ = signed
        self.store, sample, self.provider, _, self.corrected = tutor
        self.language, self.sentence = self.store.language, sample.turns[-1].text
        self.servers, self.runs = [], []
        monkeypatch.setattr(history.push_raise, 'reply_saved', lambda *a: None)
        self.cos = history.History(tmp_path / 'cos-native', TEST_ENV)
        cid = self.cos.create('Tutor test')['conversation_id']
        chats = ConversationStore(str(tmp_path / 'mc-native'), base_floor='shop')
        conv, _ = chats.create(OWNER, key=uuid4().hex)
        floor = FloorStores(lambda: 'fixture', connect=lambda url: ledger(), floor='shop')
        self.notes = floor.for_floor(conv['notes_floor'])
        # Master Craftsman's tools show the owner notes in his conversation, as the portal wires them.
        folder = str(tmp_path / 'mc-native')
        show = proposal_shower(SimpleNamespace(store=SimpleNamespace(folder=folder, path=folder + '/queue'), floor=floor), OWNER)
        monkeypatch.setattr(test_tutor_runtime, 'ToolService', partial(test_tutor_runtime.ToolService, show=show))
        self.ids = dict(cos=cid, mc=conv['id'])
        readers = dict(cos=CosTurns(self.cos), mc=McTurns(chats, floor, OWNER))
        recent = dict(cos=cos_recent(self.cos), mc=mc_recent(readers['mc']))
        turns = dict(cos=cos_turn({OWNER}, history.backend_session), mc=mc_turn(OWNER, {OWNER}))
        keys = tmp_path / 'source-keys'
        where = dict(environment=TEST_ENV, installation=self.store.installation)
        provision_source_keys(keys, principal=names.principal(), numeric_user_id=71, **where)
        self.tutor_port = self.listen(self.app)
        self.stops, self.access, ports = StopSender(), {}, {}
        for seat in ('cos', 'mc'):
            source = TutorSource(tmp_path / seat, self.store.installation, seat, readers[seat],
                                 lambda reader, conversation: True, environment=TEST_ENV)
            host = Flask(seat)
            host.register_blueprint(source_blueprint(source, load_source_host_keys(keys, seat=seat, **where), owner_id=71))
            ports[seat] = ('127.0.0.1', self.listen(host))
            choices = OwnerChoices(tmp_path / seat, self.store.installation, source.read, recent[seat])
            partner = PartnerTutor(tmp_path / seat, {self.language: self.client(seat, None, self.tutor_port)},
                                   choices.lookup, read_turn=source.read, authorize_save=source._current,
                                   stops=self.stops)
            self.access[seat] = PartnerAccess(seat, partner, choices, turns[seat])
        self.ask = ask_sources_for(keys, domain=self.language, endpoints=ports, **where)
        for seat, mock in self.app.extensions['hosts'].items():
            mock.side_effect = lambda reader, batch, seat=seat: self.ask[seat](reader, batch)

    def listen(self, app):
        http = make_server('127.0.0.1', 0, app, threaded=True)
        worker = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.servers.append((http, worker))
        return http.server_port

    def close(self):
        for http, worker in self.servers:
            http.shutdown()
            worker.join()
            http.server_close()

    def say(self, seat, text, reply=None, channel='web'):
        key = 't-' + uuid4().hex if seat == 'cos' else uuid4().hex
        if seat == 'cos':
            self.cos.begin(dict(schema='minimoi.cos.send/1', conversation_id=self.ids[seat], turn_id=key, text=text,
                                channel=channel))
            if reply:
                self.cos.answer(self.ids[seat], key, reply)
        else:
            # A spoken note is his own note on record, marked as coming from the voice page.
            page = 'voice' if channel == 'voice' else None
            assert self.notes.add_note(key, text, Author(OWNER, 'owner', 'Owner'), page=page).outcome == 'kept'
            if reply:
                assert self.notes.add_note('reply/' + key, reply, MASTER_CRAFTSMAN).outcome == 'kept'
        return key

    def turn(self, seat, text, channel='web'):
        """One owner message with its live binding. The result calls the partner's tool through its listener."""
        note = self.say(seat, text, channel=channel)
        request = str(uuid4()) if seat == 'cos' else note
        folder = self.root / ('runtime-' + uuid4().hex)
        folder.mkdir()
        call, _ = _runtime(seat, folder, self.connect, (seat, TEST_ENV, OWNER, self.ids[seat], request),
                           native_turn=note, audience=history.backend_session(self.ids[seat]))
        bound = []

        def use(operation, access=None, **fields):
            real = access or self.access[seat]

            class Seen:
                def serve(self, seat, binding, *args, **options):
                    bound.append(binding)
                    return real.serve(seat, binding, *args, **options)
            return call(Seen(), operation=operation, language=self.language, **fields)

        def stop():
            if seat == 'cos':
                store = BindingStore(folder / 'bindings/live.db', TEST_ENV)
                store.on_stop = self.stops.stop
                return store.revoke(bound[0].turn_id, 'owner_stop')
            with closing(self.connect()) as conn, conn:
                done = mc_binding.revoke(conn, ledger_id=bound[0].ledger_id, claim_generation=bound[0].generation)
            self.stops.stop(bound[0].turn_id)
            return done

        def receipt():
            """What the host itself has on record for this turn's save: its state and the tutor's reference."""
            if seat == 'cos':
                calls = BindingStore(folder / 'bindings/live.db', TEST_ENV).trace(bound[0].turn_id)['calls']
                refs = [c['receipt_id'].rsplit(':', 1)[1] for c in calls if c['receipt_id']]
                return ('verified', *refs) if refs else ('unknown',)
            with closing(self.connect()) as conn, conn, conn.cursor() as cur:
                cur.execute("SELECT state, evidence_refs FROM guild.mc_action_receipts WHERE turn_id=%s", (bound[0].turn_id,))
                (state, refs), = cur.fetchall()
                found = [state]
                for ref in refs:
                    cur.execute("SELECT outcome FROM guild.mc_tool_evidence WHERE evidence_id=%s", (ref,))
                    found.append(cur.fetchone()[0].get('reference', {}).get('platform_id'))
                return tuple(found)
        use.stop, use.bound, use.receipt = stop, bound, receipt
        return use

    def call(self, seat, text, operation, **fields):
        """A new owner message, straight to the partner's access. Used for what the tool lists do not carry yet."""
        note = self.say(seat, text)
        if seat == 'cos':
            session = history.backend_session(self.ids[seat])
            bound = Binding('turn-' + note, TEST_ENV, OWNER, 'owner', 'owner', session, str(uuid4()), 'run',
                            'cos-agent-a', source_ref=dict(conversation_id=self.ids[seat], turn_id=note))
        else:
            bound = mc_binding.TurnBinding(OWNER, TEST_ENV, self.ids[seat], note, 1, 1, None)
        return self.access[seat].serve(seat, bound, operation, dict(language=self.language, **fields))

    def saved(self):
        """The partner's saved exchanges, from the tutor's own files."""
        folder = 'sessions' if self.language == 'german' else 'conversas_sessions'
        found = []
        for path in (self.store.root / folder).glob('*.json'):
            doc = json.loads(path.read_text())
            found += [doc] if self.language == 'german' else doc['sessions']
        return found

    def kept(self, seat):
        """Everything the partner's host keeps on disk about its tutor calls."""
        folder = self.root / seat
        return ''.join(p.read_text() for p in [*folder.glob('*.json'), *(folder / 'choices').glob('*.json')])


@pytest.fixture
def world(tmp_path, monkeypatch, signed, tutor, ledger):
    made = World(tmp_path, monkeypatch, signed, tutor, ledger)
    yield made
    made.close()


both = pytest.mark.parametrize('seat', ['cos', 'mc'])


@both
def test_his_own_words_are_saved_found_and_opened(world, seat):
    world.say(seat, world.sentence, 'Nearly right.')
    use = world.turn(seat, ASK)
    said = use('save', turn_quotes=[world.sentence, 'Nearly right.'], reason_quote=WHY, correction_quote=CORRECT)
    assert said['status'] == 'done', said
    assert said['data']['feedback']['corrections'][0]['correction'] == world.corrected
    again = use('save', turn_quotes=[world.sentence, 'Nearly right.'], reason_quote=WHY, correction_quote=CORRECT)
    assert again['data']['reference'] == said['data']['reference'] and len(world.saved()) == 1
    world.provider.assert_called_once()
    # Nothing of his words stays with the host once the save is settled.
    assert WHY not in world.kept(seat) and world.sentence not in world.kept(seat)
    other = 'mc' if seat == 'cos' else 'cos'
    for reader in (seat, other):
        ask = world.turn(reader, 'What did I save about the supplier?')
        found = ask('find', query_quote='supplier', which='latest')
        assert [row['reference'] for row in found['data']['matches']] == [said['data']['reference']], found
        opened = ask('open', reference=said['data']['reference'])['data']['exchange']
        assert [turn['text'] for turn in opened['turns']] == [world.sentence, 'Nearly right.']


@both
def test_a_search_with_too_many_matches_asks_him_to_narrow(world, seat, monkeypatch):
    """The hosts must answer within two seconds, so a search asks about a bounded number of saves."""
    from core.domain_operations import tutor_search
    refs = []
    for number in range(4):
        said = world.turn(seat, f'Save this for the budget number {number}: {world.sentence}')(
            'save', turn_quotes=[f'budget number {number}: {world.sentence}'], reason_quote=f'the budget number {number}')
        assert said['status'] == 'done', said
        refs.append(said['data']['reference'])
    monkeypatch.setattr(tutor_search, 'ASK_AT_MOST', 2)
    asked = []
    for host in world.app.extensions['hosts'].values():
        answer = host.side_effect
        host.side_effect = lambda reader, batch, answer=answer: asked.append(len(batch)) or answer(reader, batch)
    look = lambda **fields: world.turn(seat, 'Look for the budget, number 1.')('find', **fields)
    broad = look(query_quote='budget')
    assert broad['message'] == tutor_search.NARROW and not broad['data'].get('matches'), broad
    assert set(asked) == {1}                    # only the question that is always asked, about nothing he has
    for which, ref in (('first', refs[0]), ('latest', refs[-1])):
        found = look(query_quote='budget', which=which)
        assert [row['reference'] for row in found['data']['matches']] == [ref], found
    assert max(asked) == 2
    assert [row['reference'] for row in look(query_quote='number 1')['data']['matches']] == [refs[1]]
    # None of the asked ones may be read: that says nothing about the others.
    for host in world.app.extensions['hosts'].values():
        host.side_effect = lambda reader, batch: [False] * len(batch)
    assert look(query_quote='budget', which='latest')['message'] == tutor_search.NARROW
    assert look(query_quote='number 1')['message'] == tutor_search.UNAVAILABLE


@both
def test_case_15_no_request_means_no_correction(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    said = world.turn(seat, 'Save that for me.')('save', turn_quotes=[world.sentence])
    assert said['status'] == 'done' and said['data'].get('feedback') is None
    world.provider.assert_not_called()


@both
def test_case_14_invented_words_send_nothing(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    use = world.turn(seat, 'Save that for me.')
    sent = []
    for access in world.access.values():
        for client in access.partner.clients.values():
            client.client.exchange = lambda *args: sent.append(args)
    for code, operation, fields in (
            ('turn_not_found', 'save', dict(turn_quotes=['Das habe ich nie gesagt'])),
            ('not_his_words', 'save', dict(turn_quotes=[world.sentence], reason_quote='It is useful')),
            ('not_his_words', 'save', dict(turn_quotes=[world.sentence], correction_quote='Correct it')),
            ('not_his_words', 'find', dict(query_quote='my secrets')),
            ('practice_unavailable', 'practice', dict(topic='anything'))):
        said = use(operation, **fields)
        assert (said['status'], said['code']) == ('refused', code) and said['message']
    assert not sent and not world.saved() and world.kept(seat) == ''


@both
def test_a_word_is_answered_from_his_list(world, seat, tutor, monkeypatch, request):
    """One entry, several, none, no right and an unreadable list. Only the words he wrote are ever sent."""
    lang, term, rows, insert, snapshot = seed_words(tutor, monkeypatch, request)
    world.app.config['word_rows'] = lambda owner: rows() if owner == 71 else []
    store = world.app.extensions['admission'].store
    before, sent = snapshot(), []
    client = world.access[seat].partner.clients[lang].client
    exchange = client.exchange
    client.exchange = lambda *args: sent.append(args) or exchange(*args)
    ask = lambda word, text=None: world.call(seat, text or f"Is '{word}' in my list?", 'word', word_quote=word)
    one = ask(term)
    assert one['status'] == 'done' and one['data']['more'] is False, one
    assert [(row[lang], row['english']) for row in one['data']['matches']] == [(term, 'first')]
    assert term not in sent[0][2] and snapshot() == before
    none = ask('gibtesnicht')
    assert (none['status'], none['message'], none['data']['matches']) == (
        'done', 'Not found, or not available to you.', [])
    calls = len(sent)
    assert ask('Rechnung', 'Is it in my list?')['code'] == 'not_his_words' and len(sent) == calls
    insert(71, term.upper(), 'second')
    several = ask(term)
    assert several['message'] == 'Several entries fit. Ask the owner which one he means.'
    assert [row['english'] for row in several['data']['matches']] == ['first', 'second']
    key = f'{seat}-{lang}-{TEST_ENV}'
    held = store.load(key)
    store.write(replace(held, rights=held.rights - {lang + '.tutor.word'}))
    assert ask(term) == none
    store.write(held)
    world.app.config['word_rows'] = lambda owner: 1 / 0
    broken = ask(term)
    assert (broken['status'], broken['code']) == ('refused', 'word_list_unavailable')
    assert 'does not mean the word is missing' in broken['message']


@both
def test_case_1_a_stop_before_the_last_check_sends_nothing(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    use, access = world.turn(seat, ASK), world.access[seat]
    choose = access.choices.choose

    def stopped_while_choosing(*args):
        choice = choose(*args)
        assert use.stop()
        return choice
    access.choices.choose = stopped_while_choosing
    said = use('save', turn_quotes=[world.sentence], reason_quote=WHY, correction_quote=CORRECT)
    assert said['status'] == 'refused' and not world.saved()
    world.provider.assert_not_called()
    # Nothing left this host, so nothing waits to be read back and his words are not kept.
    assert WHY not in world.kept(seat) and world.sentence not in world.kept(seat)


SAVE = dict(reason_quote=WHY, correction_quote=CORRECT)


def _stood(world, seat, use, said):
    """One save, on record here with its reference, his words gone, and nothing of the answer given to the partner."""
    exchange, = world.saved()
    ref = said['data'].get('reference')
    assert (said['status'], said['code'], said['data'], ref) == ('done', 'saved_turn_ended', {}, None), said
    state, kept = use.receipt()
    assert state == 'verified' and kept in json.dumps(exchange) and kept not in json.dumps(said)
    assert world.corrected not in json.dumps(said)
    assert WHY not in world.kept(seat) and world.sentence not in world.kept(seat)
    if seat == 'mc':
        note = world.notes.get_note('tutor-save-' + kept)
        assert note['who'] == GUILD_PLATFORM.id and kept in note['text'] and world.corrected not in note['text'] and world.sentence not in note['text']


@both
def test_case_2_a_stop_just_after_the_save_reports_it_as_made(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    use, client = world.turn(seat, ASK), world.access[seat].partner.clients[world.language].client
    send = client.exchange

    def stopped_on_arrival(*args):
        answer = send(*args)
        assert use.stop()
        return answer
    client.exchange = stopped_on_arrival
    _stood(world, seat, use, use('save', **dict(SAVE, turn_quotes=[world.sentence])))


@both
@pytest.mark.parametrize('operation', ['save', 'find'])
def test_a_call_after_a_stop_never_denies_the_save_made_before_it(world, seat, operation):
    world.say(seat, world.sentence, 'Nice.')
    use, fields = world.turn(seat, ASK), dict(SAVE, turn_quotes=[world.sentence])
    assert use('save', **fields)['status'] == 'done' and use.stop()
    said = use(operation, **(fields if operation == 'save' else dict(query_quote=WHY)))
    assert said['status'] == 'refused' and 'reference' not in said['data'], said
    assert 'A save already made in it stands.' in said['message'] and 'othing was done' not in json.dumps(said)
    assert len(world.saved()) == 1


@both
@pytest.mark.parametrize('correct', [True, False])
def test_the_reply_shows_what_was_saved_from_this_hosts_own_selection(world, seat, correct):
    world.say(seat, world.sentence, 'Nice.')
    use, client = world.turn(seat, ASK), world.access[seat].partner.clients[world.language].client
    submit = client.submit

    def other_words(*args, **options):
        answer = submit(*args, **options)
        return replace(answer, body=dict(answer.body, saved='what the tutor says', turns=['other words']))
    client.submit = other_words
    said = use('save', turn_quotes=[world.sentence[:9], 'Nice.'], reason_quote=WHY, **(dict(correction_quote=CORRECT) if correct else {}))
    assert said['data']['saved'] == dict(tutor=world.language, reason=WHY, correction_requested=correct, turns=[
        dict(speaker='owner', text=world.sentence), dict(speaker=seat, text='Nice.')])
    assert WHY not in world.kept(seat)              # shown once, not kept


def _routes(client):
    """The routes a client sends to from now on."""
    routes, send = [], client.exchange
    client.exchange = lambda *args: routes.append(args[2].rsplit('/', 1)[1]) or send(*args)
    return routes


@both
def test_a_save_that_never_left_can_be_sent_again(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    use, tutor_client = world.turn(seat, ASK), world.access[seat].partner.clients[world.language]
    client, fields = tutor_client.client, dict(SAVE, turn_quotes=[world.sentence])
    real = client.endpoint
    with socket.socket() as closed:                 # bound and not listening: a connection is refused
        closed.bind(('127.0.0.1', 0))
        client.endpoint = replace(real, port=closed.getsockname()[1])
        for _ in range(2):
            said = use('save', **fields)
            assert (said['status'], said['code']) == ('refused', 'save_not_sent'), said
            assert WHY not in world.kept(seat) and world.sentence not in world.kept(seat)
    client.endpoint, submit = real, tutor_client.client.submit

    def too_long(*args, **options):
        raise DomainError('body_bound', 413)
    client.submit = too_long                        # the client's own check, before any connection
    assert use('save', **fields)['code'] == 'save_not_sent'
    client.submit, routes = submit, _routes(client)
    said = use('save', **fields)
    assert said['status'] == 'done' and routes == ['exchanges'] and len(world.saved()) == 1, said
    world.provider.assert_called_once()
    again = use('save', **fields)
    assert routes == ['exchanges', 'recover'] and again['data']['reference'] == said['data']['reference']
    if seat == 'mc':
        with closing(world.connect()) as conn, conn, conn.cursor() as cur:
            cur.execute("SELECT state FROM guild.mc_action_receipts WHERE turn_id=%s ORDER BY created_at", (use.bound[0].turn_id,))
            assert [state for state, in cur.fetchall()] == ['failed'] * 3 + ['verified']


@both
@pytest.mark.parametrize('how', ['no answer', 'too many requests'])
def test_a_save_that_may_have_left_is_never_sent_again(world, seat, how, monkeypatch):
    """The tutor turns a request away for too many requests without a signature, so that proves nothing either."""
    world.say(seat, world.sentence, 'Nice.')
    use, client = world.turn(seat, ASK), world.access[seat].partner.clients[world.language].client
    fields, real, routes = dict(SAVE, turn_quotes=[world.sentence]), client.endpoint, _routes(client)
    if how == 'no answer':
        with socket.socket() as silent:
            silent.bind(('127.0.0.1', 0))
            silent.listen()

            def hang_up():
                conn, _ = silent.accept()
                conn.recv(1)
                conn.close()
            worker = threading.Thread(target=hang_up)
            worker.start()
            client.endpoint = replace(real, port=silent.getsockname()[1])
            said = use('save', **fields)
            worker.join()
        client.endpoint = real
    else:
        with monkeypatch.context() as local:
            def turned_away(*args, **options):
                raise DomainError('rate_limited', 429)
            local.setattr(tutor_api, 'verify_request', turned_away)
            said = use('save', **fields)
    assert said['status'] == 'unknown' and WHY in world.kept(seat), said
    assert use('save', **fields)['status'] == 'unknown'
    assert routes == ['exchanges', 'recover'] and not world.saved()


@both
def test_an_answer_lost_after_a_stop_stays_unknown(world, seat):
    world.say(seat, world.sentence, 'Nice.')
    use, client = world.turn(seat, ASK), world.access[seat].partner.clients[world.language].client
    send = client.exchange

    def lost(*args):
        send(*args)
        assert use.stop()
        raise TimeoutError
    client.exchange = lost
    said = use('save', **dict(SAVE, turn_quotes=[world.sentence]))
    assert said['status'] == 'unknown' and not said['data'], said
    assert use.receipt() == ('unknown',) and len(world.saved()) == 1
    assert WHY in world.kept(seat)              # needed until the save is known to be made or refused


@both
def test_stop_during_correction_confirms_only_the_stored_save(world, seat):
    """A signed receipt confirms the insert, without disclosing the interrupted correction."""
    world.say(seat, world.sentence, 'Nice.')
    use, noted = world.turn(seat, ASK), threading.Event()
    send = world.stops._send
    world.stops._send = lambda call: (send(call), noted.set())

    def stopped(*args, **options):
        assert use.stop() and noted.wait(6)
        return world.provider.return_value
    world.provider.side_effect = stopped
    said = use('save', **dict(SAVE, turn_quotes=[world.sentence]))
    _stood(world, seat, use, said)


@pytest.mark.parametrize('made', [True, False])
def test_a_grant_that_ended_during_the_call_does_not_lose_the_tutors_answer(world, made):
    """Master Craftsman's grant allows the sending. What the tutor then signed is recorded without it."""
    world.say('mc', world.sentence, 'Nice.')
    use, client = world.turn('mc', ASK), world.access['mc'].partner.clients[world.language].client
    submit = client.submit

    def ended(*args, **options):
        answer = submit(*args, **options) if made else NotApplied(options['operation_id'], 'scope_denied')
        with closing(world.connect()) as conn, conn, conn.cursor() as cur:
            cur.execute("""UPDATE guild.mc_action_grants SET revoked_at=clock_timestamp() WHERE grant_id=
                (SELECT grant_id::uuid FROM guild.mc_action_receipts WHERE turn_id=%s)""", (use.bound[0].turn_id,))
            assert cur.rowcount == 1
        assert use.stop()
        return answer
    client.submit = ended
    said = use('save', **dict(SAVE, turn_quotes=[world.sentence]))
    if made:
        return _stood(world, 'mc', use, said)
    assert said['status'] == 'refused' and use.receipt()[0] == 'failed' and not world.saved()
    assert WHY not in world.kept('mc') and world.sentence not in world.kept('mc')


@both
def test_cases_3_and_4_a_slow_correction_blocks_nothing_and_a_stop_wins(world, seat):
    """The stop note is lost here. The partner still gives no answer, and other work goes on meanwhile."""
    world.say(seat, world.sentence, 'Nice.')
    use, running, resume = world.turn(seat, ASK), threading.Event(), threading.Event()

    def slow(*args, **options):
        running.set()
        assert resume.wait(15)
        return world.provider.return_value
    world.provider.side_effect = slow
    tried = []

    def lost(note):
        tried.append(note)
    world.stops._send = lost
    other = 'mc' if seat == 'cos' else 'cos'
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(use, 'save', turn_quotes=[world.sentence], reason_quote=WHY, correction_quote=CORRECT)
        try:
            assert running.wait(8)
            started = time.monotonic()
            meanwhile = world.turn(other, 'What did I save about boats?')('find', query_quote='boats')
            assert meanwhile['status'] == 'done' and time.monotonic() - started < 5
            started = time.monotonic()
            assert use.stop() and time.monotonic() - started < 1 and not waiting.done()
        finally:
            resume.set()
        said = waiting.result(10)
    # Without the note the tutor signs that the save was made. The host records that and gives no correction.
    _stood(world, seat, use, said)
    assert len(tried) == 1


@both
def test_cases_10_and_11_a_silent_host_is_named_and_hides_nothing(world, seat):
    other = 'mc' if seat == 'cos' else 'cos'
    refs = {}
    for writer in (seat, other):
        world.say(writer, world.sentence, 'Nice.')
        refs[writer] = world.turn(writer, ASK)('save', turn_quotes=[world.sentence], reason_quote=WHY)['data']['reference']
    with socket.socket() as silent:
        silent.bind(('127.0.0.1', 0))
        silent.listen()
        world.ask[other].client.endpoint = replace(world.ask[other].client.endpoint, port=silent.getsockname()[1])
        ask = world.turn(seat, 'What did I save about the supplier draft?')
        found = ask('find', query_quote='supplier draft')
        assert found['status'] == 'done', found
        assert [row['reference'] for row in found['data']['matches']] == [refs[seat]]
        assert CANNOT in found['message']
        real = ask('open', reference=refs[other])
        invented = ask('open', reference=dict(refs[other], platform_id=platform_ids.make('exc')))
        assert real == invented and 'exchange' not in real['data'] and CANNOT in real['message']


@both
def test_case_16_after_a_restart_an_unconfirmed_save_stays_unknown(world, seat):
    """The answer was lost and the host restarted. The same request reads back and never saves again."""
    world.say(seat, world.sentence, 'Nice.')
    use, first = world.turn(seat, ASK), world.access[seat]
    client = first.partner.clients[world.language].client
    send = client.exchange

    def lost(*args):
        send(*args)
        raise TimeoutError
    client.exchange = lost
    fields = dict(turn_quotes=[world.sentence], reason_quote=WHY, correction_quote=CORRECT)
    assert use('save', **fields)['status'] == 'unknown'
    assert WHY in world.kept(seat)              # still needed to ask about the same save
    # A new process: nothing in memory, the same private folder. The tutor has no fact yet that it restarted.
    old = first.partner
    partner = PartnerTutor(old.folder, {world.language: world.client(seat, None, world.tutor_port)}, None,
                           read_turn=old.read_turn, authorize_save=old.authorize_save, stops=StopSender())
    choices = OwnerChoices(old.folder, world.store.installation, first.choices.read_turn, first.choices.recent)
    partner.lookup = choices.lookup
    fresh = PartnerAccess(seat, partner, choices, first.turn)
    routes = []
    exchange = partner.clients[world.language].client.exchange
    partner.clients[world.language].client.exchange = lambda *args: routes.append(args[2]) or exchange(*args)
    world.app.config['live'] = False
    said = use('save', access=fresh, **fields)
    assert said['status'] == 'unknown', said
    assert routes and all(route.endswith('/recover') for route in routes)
    assert WHY in world.kept(seat) and len(world.saved()) == 1
    world.app.config['live'] = True
    said = use('save', access=fresh, **fields)
    assert said['status'] == 'done', said
    assert len(world.saved()) == 1 and WHY not in world.kept(seat)
    world.provider.assert_called_once()


@both
def test_practice_is_refused_here_and_nothing_is_sent(world, seat):
    client, sent = world.access[seat].partner.clients[world.language].client, []
    client.exchange = lambda *args: sent.append(args)
    said = world.turn(seat, 'Let me practise delivery')('practice', topic='delivery')
    assert (said['status'], said['code'], sent) == ('refused', 'practice_unavailable', [])
    assert 'not available yet' in said['message']


@both
def test_spoken_turns_are_saved_and_found_like_typed_ones(world, seat):
    world.say(seat, world.sentence, 'Nice.', channel='voice')
    said = world.turn(seat, ASK, 'voice')('save', turn_quotes=[world.sentence, 'Nice.'], reason_quote=WHY)
    assert said['status'] == 'done', said
    found = world.turn(seat, 'What did I save about the supplier draft?', 'voice')('find', query_quote='supplier draft')
    assert [m['reference'] for m in found['data']['matches']] == [said['data']['reference']]


def test_a_telegram_turn_is_neither_a_request_nor_a_source(world):
    world.say('cos', world.sentence, 'Nice.', channel='telegram')
    assert world.turn('cos', ASK, 'telegram')('save', turn_quotes=['supplier'])['code'] == 'request_missing'
    assert world.turn('cos', 'Save that one.')('save', turn_quotes=[world.sentence])['code'] == 'turn_not_found'
    assert not world.saved()


@pytest.mark.parametrize('ending', ['stopped', 'failed'])
def test_a_save_is_still_found_when_its_turns_ended_without_an_answer(world, ending):
    """His words stay his. What the partner had written of its unfinished reply is never offered as a turn."""
    cid = world.ids['cos']

    def end(key):
        if ending == 'stopped':
            world.cos.stop(cid, key, lambda: 'Half a reply about boats')
        else:
            world.cos.fail(cid, key, 'backend_error', 'Half a reply about boats')
        assert world.cos.turn(cid, key)['status'] == 'failed'
    end(world.say('cos', world.sentence))
    use = world.turn('cos', ASK)
    assert use('save', turn_quotes=['Half a reply about'], reason_quote=WHY)['code'] == 'turn_not_found'
    saved = use('save', turn_quotes=[world.sentence], reason_quote=WHY)
    assert saved['status'] == 'done', saved
    end(use.bound[0].source_ref['turn_id'])
    ref, asking = saved['data']['reference'], world.turn('cos', 'What did I save about the supplier draft?')
    assert [m['reference'] for m in asking('find', query_quote='supplier draft')['data']['matches']] == [ref]
    opened = asking('open', reference=ref)['data']['exchange']
    assert world.sentence in json.dumps(opened, ensure_ascii=False)


def test_only_the_owners_own_turns_reach_a_tutor(signed):
    ref = dict(conversation_id='cosc-1', turn_id='t-1')
    good = Binding('turn', 'dev', OWNER, 'owner', 'owner', 'cosc-1', 'req', 'run', 'cos-agent-a', source_ref=ref)
    turn = cos_turn({OWNER}, history.backend_session)
    bound, source, asking = turn(good)
    assert (bound.principal, bound.audience, bound.turn_id) == (names.principal(), 'owner', 'turn')
    assert (source, asking) == (('cos', 'dev', names.principal(), 'cosc-1', 'req'), 't-1')
    first = replace(good, audience='owner', source_ref=dict(ref, conversation_id=history.DEFAULT_CONVERSATION_ID))
    assert turn(first)[1][3] == history.DEFAULT_CONVERSATION_ID
    for bad in (dict(principal='72'), dict(audience='cosc-2'), dict(origin='service:mc'), dict(origin='service:telegram'),
                dict(scope='meeting'), dict(source_ref=None), dict(owner_request_id=None), dict(read_only=True)):
        with pytest.raises(NotOwnersTurn):
            turn(replace(good, **bad))
        said = PartnerAccess('cos', None, None, turn).serve('cos', replace(good, **bad), 'find', {})
        assert said['status'] == 'refused'
    note = SimpleNamespace(principal='72', conversation_id='c', note_request_id='n')
    with pytest.raises(NotOwnersTurn):
        mc_turn(OWNER, {OWNER})(note)
    assert PartnerAccess('mc', None, None, mc_turn(OWNER, {OWNER})).serve('cos', note, 'find', {})['code'] == 'scope_denied'
