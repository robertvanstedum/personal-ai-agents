"""Part H of the door: version 2 signs the origin. The receiver names question vs change."""
from uuid import uuid4

import hashlib
import pytest

from core.domain_api.auth import Authenticator, tutor_authenticator
from core.domain_api.client import DomainClient, Endpoint, Unknown
from core.domain_api.contract import (
    DomainError, KeyProfile, RequestOrigin, RouteRule, RouteTable, TransportUnknown, packed,
)
from core.domain_api.protocol import (
    VERSION_2, request_headers, response_signature, tutor_signed_routes,
)

CAP = 'german.tutor.save'
READ = 'german.tutor.read'
NOW = 1800000000
QUERY = '/internal/domain-api/v1/german/tutor/exchanges/query'
SAVE = '/internal/domain-api/v1/german/tutor/exchanges'
RECOVER = '/internal/domain-api/v1/german/tutor/exchanges/recover'
OP = '12345678-1234-4234-8234-123456789abc'
CNV = 'cnv-' + 'a' * 32
TRN = 'trn-' + 'b' * 32
TRN2 = 'trn-' + 'c' * 32
THR = 'thr-' + 'd' * 32
PRACTICE = '/internal/domain-api/v1/german/tutor/practice/' + CNV + '/invite'
WORDS = '/internal/domain-api/v1/german/tutor/words/haus'


def origin(**kwargs):
    params = dict(installation='production', conversation_id=CNV, turn_id=TRN)
    params.update(kwargs)
    return RequestOrigin(**params)


def profile(**kwargs):
    params = dict(key_id='cos-german-staging', principal='robert', actor='cos', environment='staging',
                  domain='german', capabilities=frozenset({CAP, READ}), secret=b'k' * 32,
                  numeric_user_id=7, installation='production')
    params.update(kwargs)
    return KeyProfile(**params)


def auth_for(key, routes=None):
    if routes is None:
        return tutor_authenticator(lambda _: key, domain='german', environment='staging',
                                   clock=lambda: NOW, installation='production')
    return Authenticator(lambda _: key, domain='german', environment='staging', clock=lambda: NOW,
                         versions=frozenset({VERSION_2}), installation='production', routes=routes)


def signed(key, *, route, raw, operation, kind, origin, method='POST'):
    return request_headers(key, method=method, route=route, raw=raw, operation=operation, now=NOW,
                           version=VERSION_2, origin=origin, kind=kind)


def save_body(**kwargs):
    body = dict(conversation_id=CNV, requesting_turn=TRN,
                turns=[{'speaker': 'owner', 'text': 'Hallo', 'turn_id': TRN2}],
                review_requested=False)
    body.update(kwargs)
    return packed(body)


def test_private_question_posts_without_an_operation_id():
    key = profile()
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', origin=origin())
    context = auth_for(key).verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    assert context.kind == 'question' and context.operation_id == '' and context.origin.turn_id == TRN
    assert context.profile.principal == 'robert'


def test_open_shares_the_find_post_question_route():
    key = profile()
    raw = packed({'conversation_id': CNV, 'which': 'open', 'turn_id': TRN})
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', origin=origin())
    context = auth_for(key).verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)
    assert context.kind == 'question' and context.method == 'POST' and context.operation_id == ''


def test_question_with_an_operation_id_is_refused():
    key = profile()
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    with pytest.raises(DomainError, match='query_operation_refused'):
        signed(key, route=QUERY, raw=raw, operation=OP, kind='question', origin=origin())


def test_caller_label_that_disagrees_with_the_receiver_is_refused():
    key = profile()
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    headers = signed(key, route=QUERY, raw=raw, operation=OP, kind='change', origin=origin())
    with pytest.raises(DomainError, match='request_kind_invalid'):
        auth_for(key).verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)


def test_signed_origin_disagreeing_with_the_body_is_refused():
    key = profile()
    raw = packed({'conversation_id': 'cnv-' + 'e' * 32, 'query': 'Hallo', 'which': 'all'})
    headers = signed(key, route=QUERY, raw=raw, operation='', kind='question', origin=origin())
    with pytest.raises(DomainError, match='origin_mismatch'):
        auth_for(key).verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)


def test_origin_does_not_grant_a_missing_capability():
    key = profile(capabilities=frozenset({READ}))
    raw = packed({'conversation_id': CNV, 'requesting_turn': TRN, 'turns': [{'turn_id': TRN2}],
                  'review_requested': False})
    selected = origin(selected_message_ids=(TRN2,))
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change', origin=selected)
    with pytest.raises(DomainError, match='scope_denied'):
        auth_for(key).verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=CAP)


def test_save_requires_selected_message_ids_and_keeps_a_work_thread():
    key = profile()
    selected = origin(selected_message_ids=(TRN2,), work_thread_id=THR)
    raw = packed({'conversation_id': CNV, 'requesting_turn': TRN, 'work_id': THR,
                  'turns': [{'speaker': 'owner', 'text': 'Hallo', 'turn_id': TRN2}],
                  'review_requested': False})
    headers = signed(key, route=SAVE, raw=raw, operation=OP, kind='change', origin=selected)
    context = auth_for(key).verify(method='POST', route=SAVE, raw=raw, headers=headers, capability=CAP)
    assert context.kind == 'change' and context.origin.work_thread_id == THR
    assert context.origin.selected_message_ids == (TRN2,)
    empty = origin()
    raw_empty = packed({'conversation_id': CNV, 'requesting_turn': TRN, 'turns': [],
                        'review_requested': False})
    headers_empty = signed(key, route=SAVE, raw=raw_empty, operation=OP, kind='change', origin=empty)
    with pytest.raises(DomainError, match='origin_invalid'):
        auth_for(key).verify(method='POST', route=SAVE, raw=raw_empty, headers=headers_empty, capability=CAP)


def test_recover_is_a_post_change_with_an_operation_id():
    key = profile()
    selected = origin(selected_message_ids=(TRN2,))
    raw = save_body()
    headers = signed(key, route=RECOVER, raw=raw, operation=OP, kind='change', origin=selected)
    context = auth_for(key).verify(method='POST', route=RECOVER, raw=raw, headers=headers, capability=CAP)
    assert context.kind == 'change' and context.operation_id == OP


def test_practice_and_word_lookup_are_get_questions():
    key = profile()
    blank = origin()
    for route in (PRACTICE, WORDS):
        headers = signed(key, route=route, raw=b'', operation='', kind='question', origin=blank,
                         method='GET')
        context = auth_for(key).verify(method='GET', route=route, raw=b'', headers=headers, capability=READ)
        assert context.kind == 'question' and context.method == 'GET' and context.operation_id == ''


def test_wrong_method_on_a_tutor_route_is_refused():
    key = profile()
    query = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    get_find = signed(key, route=QUERY, raw=b'', operation='', kind='question', origin=origin(),
                      method='GET')
    with pytest.raises(DomainError, match='method_invalid'):
        auth_for(key).verify(method='GET', route=QUERY, raw=b'', headers=get_find, capability=READ)
    post_practice = signed(key, route=PRACTICE, raw=query, operation='', kind='question', origin=origin())
    with pytest.raises(DomainError, match='method_invalid'):
        auth_for(key).verify(method='POST', route=PRACTICE, raw=query, headers=post_practice,
                             capability=READ)
    selected = origin(selected_message_ids=(TRN2,))
    with pytest.raises(DomainError, match='method_invalid'):
        signed(key, route=SAVE, raw=save_body(), operation=OP, kind='change', origin=selected,
               method='GET')


def test_a_change_without_an_operation_id_is_refused():
    key = profile()
    selected = origin(selected_message_ids=(TRN2,))
    with pytest.raises(DomainError, match='operation_id_invalid'):
        signed(key, route=SAVE, raw=save_body(), operation='', kind='change', origin=selected)
    with pytest.raises(DomainError, match='operation_id_invalid'):
        signed(key, route=RECOVER, raw=save_body(), operation='not-a-uuid', kind='change',
               origin=selected)


def test_a_change_cannot_be_named_as_a_get():
    with pytest.raises(DomainError, match='route_invalid'):
        RouteRule('change', frozenset({VERSION_2}), frozenset({'GET'}))


def test_mixed_versions_cannot_be_constructed():
    key = profile()
    table = tutor_signed_routes('german')
    with pytest.raises(DomainError, match='installation_scope_invalid'):
        Authenticator(lambda _: key, domain='german', environment='staging', clock=lambda: NOW,
                      versions=frozenset({'1', '2'}), installation='production', routes=table)
    v1_rule = RouteRule('question', frozenset({'1'}), frozenset({'POST'}))
    mixed_table = RouteTable({'/internal/domain-api/v1/german/lookup': v1_rule})
    with pytest.raises(DomainError, match='installation_scope_invalid'):
        Authenticator(lambda _: key, domain='german', environment='staging', clock=lambda: NOW,
                      versions=frozenset({VERSION_2}), installation='production', routes=mixed_table)


def test_tutor_authenticator_is_version_2_only():
    key = profile()
    auth = tutor_authenticator(lambda _: key, domain='german', environment='staging',
                               installation='production', clock=lambda: NOW)
    assert auth.versions == frozenset({VERSION_2})
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    headers = request_headers(key, method='POST', route=QUERY, raw=raw, operation=str(uuid4()), now=NOW)
    with pytest.raises(DomainError, match='authentication_required'):
        auth.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)


@pytest.mark.parametrize('domain', ['german', 'portuguese'])
def test_both_tutors_accept_a_version_2_question(domain):
    read, save = domain + '.tutor.read', domain + '.tutor.save'
    key = profile(domain=domain, capabilities=frozenset({read, save}),
                  key_id='cos-' + domain + '-staging')
    query = '/internal/domain-api/v1/' + domain + '/tutor/exchanges/query'
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    headers = signed(key, route=query, raw=raw, operation='', kind='question', origin=origin())
    auth = tutor_authenticator(lambda _: key, domain=domain, environment='staging',
                               installation='production', clock=lambda: NOW)
    context = auth.verify(method='POST', route=query, raw=raw, headers=headers, capability=read)
    assert context.version == VERSION_2 and context.kind == 'question'


def test_version_1_is_refused_on_a_tutor_receiver():
    key = profile()
    raw = packed({'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'})
    headers = request_headers(key, method='POST', route=QUERY, raw=raw, operation=str(uuid4()), now=NOW)
    with pytest.raises(DomainError, match='authentication_required'):
        auth_for(key).verify(method='POST', route=QUERY, raw=raw, headers=headers, capability=READ)


def test_default_and_explicit_version_1_cannot_construct_a_tutor():
    key = profile(installation=None)
    for domain in ('german', 'portuguese'):
        with pytest.raises(DomainError, match='installation_scope_invalid'):
            Authenticator(lambda _: key, domain=domain, environment='staging', clock=lambda: NOW)
        with pytest.raises(DomainError, match='installation_scope_invalid'):
            Authenticator(lambda _: key, domain=domain, environment='staging', clock=lambda: NOW,
                          versions=frozenset({'1'}))


def test_version_2_is_refused_on_the_board_receiver():
    board = KeyProfile('board-test-dev', 'robert', 'cos', 'staging', 'guild',
                       frozenset({'guild.board.notes.read'}), b'k' * 32, numeric_user_id=7)
    v1 = Authenticator(lambda _: board, domain='guild', environment='staging', clock=lambda: NOW)
    raw = packed({'text': 'Hallo'})
    headers = signed(profile(), route=QUERY, raw=raw, operation='', kind='question', origin=origin())
    with pytest.raises(DomainError, match='authentication_required'):
        v1.verify(method='POST', route=QUERY, raw=raw, headers=headers, capability='guild.board.notes.read')


def test_unsigned_and_wrongly_signed_answers_are_unknown():
    key = profile()
    body = packed({'ok': True})
    nonce = 'a' * 32

    def unsigned(endpoint, method, route, raw, headers):
        return 200, body, ''

    def wrong(endpoint, method, route, raw, headers):
        return 200, body, 'b' * 64

    def signed_ok(endpoint, method, route, raw, headers):
        signature = response_signature(key, nonce=headers['X-MiniMoi-Nonce'], status=200, raw=body,
                                       version=VERSION_2)
        return 200, body, signature

    endpoint = Endpoint('german', '127.0.0.1', 8767)
    raw_query = {'conversation_id': CNV, 'query': 'Hallo', 'which': 'all'}
    for exchange in (unsigned, wrong):
        client = DomainClient(key, endpoint, clock=lambda: NOW, exchange=exchange, version=VERSION_2)
        with pytest.raises(TransportUnknown):
            client.ask(QUERY, raw_query, origin=origin(), capability=READ)
    client = DomainClient(key, endpoint, clock=lambda: NOW, exchange=signed_ok, version=VERSION_2)
    reply = client.ask(QUERY, raw_query, origin=origin(), capability=READ)
    assert reply.status == 200 and reply.body == {'ok': True}


def test_lost_reply_on_a_save_is_unknown_not_failed():
    key = profile()
    selected = origin(selected_message_ids=(TRN2,))
    body = {'conversation_id': CNV, 'requesting_turn': TRN,
            'turns': [{'speaker': 'owner', 'text': 'Hallo', 'turn_id': TRN2}],
            'review_requested': False}
    digest = hashlib.sha256(packed(body)).hexdigest()

    def timeout(endpoint, method, route, raw, headers):
        raise TimeoutError('private')

    client = DomainClient(key, Endpoint('german', '127.0.0.1', 8767), clock=lambda: NOW,
                          exchange=timeout, version=VERSION_2)
    result = client.submit(SAVE, body, operation_id=OP, capability=CAP,
                           expected_request_digest=digest, origin=selected)
    assert result == Unknown(OP) and 'private' not in repr(result)


def test_generic_question_route_needs_no_conversation():
    key = profile()
    rule = RouteRule('question', frozenset({VERSION_2}), frozenset({'POST'}))
    table = RouteTable({'/internal/domain-api/v1/german/lookup': rule})
    blank = RequestOrigin(installation='production')
    raw = packed({'word': 'Tisch'})
    headers = signed(key, route='/internal/domain-api/v1/german/lookup', raw=raw, operation='',
                     kind='question', origin=blank)
    context = auth_for(key, table).verify(method='POST', route='/internal/domain-api/v1/german/lookup',
                                          raw=raw, headers=headers, capability=READ)
    assert context.kind == 'question' and context.origin.conversation_id is None
