"""Purpose/version-separated HMAC envelopes; identities never come from JSON.

Serves specs/door-first-part.md parts G and H. Version 1 is the Board's present
routes. Version 2 signs the origin. An origin grants nothing.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets

from core import names, platform_ids
from core.platform_ids import IdRefused

from .contract import (
    DomainError, MAX_REQUEST, MAX_RESPONSE, RequestOrigin, RouteRule, RouteTable, decode,
    operation_id, packed, require, route_path,
)

VERSION = '1'
VERSION_2 = '2'
REQUEST_PURPOSE = 'minimoi.domain-request/1'
REQUEST_PURPOSE_V2 = 'minimoi.domain-request/2'
RESPONSE_PURPOSE = 'minimoi.domain-response/1'
RESPONSE_PURPOSE_V2 = 'minimoi.domain-response/2'
NONCE = re.compile(r'[a-f0-9]{32}')
SIGNATURE = re.compile(r'[a-f0-9]{64}')
HEADER_NAMES = ('X-MiniMoi-Domain-Version', 'X-MiniMoi-Key', 'X-MiniMoi-Audience',
                'X-MiniMoi-Environment', 'X-MiniMoi-Time', 'X-MiniMoi-Nonce',
                'Idempotency-Key', 'X-MiniMoi-Signature')
ORIGIN_KEYS = ('installation', 'conversation_id', 'turn_id', 'selected_message_ids', 'work_thread_id')
BODY_ORIGIN = {
    'installation': lambda origin: origin.installation,
    'conversation_id': lambda origin: origin.conversation_id,
    'turn_id': lambda origin: origin.turn_id,
    'requesting_turn': lambda origin: origin.turn_id,
    'work_id': lambda origin: origin.work_thread_id,
    'work_thread_id': lambda origin: origin.work_thread_id,
}


def checked_body(method, route, raw, profile, operation, *, version=VERSION, kind=None):
    require(method in {'GET', 'POST', 'PATCH'}, 'method_invalid')
    route_path(route, profile.domain)
    require(isinstance(raw, bytes) and len(raw) <= MAX_REQUEST, 'body_bound', 413)
    if version == VERSION:
        if method == 'GET':
            require(raw == b'' and operation == '', 'get_body_or_operation')
        else:
            if not (method == 'POST' and route == '/internal/domain-api/v1/guild/board/notes/query'):
                operation_id(operation)
            else:
                require(operation == '', 'query_operation_refused')
            require(bool(raw), 'json_required')
        return
    require(version == VERSION_2 and kind in {'question', 'change'}, 'request_kind_invalid')
    if kind == 'change':
        require(method in {'POST', 'PATCH'}, 'method_invalid')
        operation_id(operation)
        require(bool(raw), 'json_required')
        return
    require(operation == '', 'query_operation_refused')
    if method == 'GET':
        require(raw == b'', 'get_body_or_operation')
        return
    require(method == 'POST' and bool(raw), 'json_required')


def checked_origin(origin, *, rule, profile, installation):
    """Refuse a missing required field. Matching the key is not a grant of rights."""
    require(isinstance(origin, RequestOrigin), 'origin_invalid')
    try:
        names.require_installation(origin.installation)
    except names.UnknownName:
        raise DomainError('origin_invalid') from None
    require(origin.installation == profile.installation == installation, 'scope_denied', 403)
    if rule.conversation:
        try:
            platform_ids.parse(origin.conversation_id, 'cnv')
            platform_ids.parse(origin.turn_id, 'trn')
        except IdRefused:
            raise DomainError('origin_invalid') from None
    else:
        require(origin.conversation_id is None and origin.turn_id is None, 'origin_invalid')
    if rule.selected_messages:
        require(isinstance(origin.selected_message_ids, tuple)
                and 1 <= len(origin.selected_message_ids) <= 100, 'origin_invalid')
        try:
            for item in origin.selected_message_ids:
                platform_ids.parse(item, 'trn')
        except IdRefused:
            raise DomainError('origin_invalid') from None
    else:
        require(origin.selected_message_ids == (), 'origin_invalid')
    if origin.work_thread_id is not None:
        try:
            platform_ids.parse(origin.work_thread_id, 'thr')
        except IdRefused:
            raise DomainError('origin_invalid') from None
    return origin


def parse_origin(text):
    require(isinstance(text, str) and text, 'origin_invalid')
    value = decode(text.encode('utf-8'))
    require(set(value) == set(ORIGIN_KEYS), 'origin_invalid')
    selected = value['selected_message_ids']
    require(isinstance(selected, list) and all(isinstance(item, str) for item in selected), 'origin_invalid')
    for key in ('conversation_id', 'turn_id', 'work_thread_id'):
        require(value[key] is None or isinstance(value[key], str), 'origin_invalid')
    return RequestOrigin(value['installation'], value['conversation_id'], value['turn_id'],
                         tuple(selected), value['work_thread_id'])


def refuse_origin_disagreement(raw, origin):
    """The signed origin wins. A body field that names a different value is refused."""
    if not raw:
        return
    body = decode(raw)
    for key, getter in BODY_ORIGIN.items():
        if key in body and body[key] != getter(origin):
            require(False, 'origin_mismatch')
    if 'selected_message_ids' in body:
        require(body['selected_message_ids'] == list(origin.selected_message_ids), 'origin_mismatch')
    turns = body.get('turns')
    if origin.selected_message_ids and isinstance(turns, list):
        ids = [row.get('turn_id') for row in turns if isinstance(row, dict)]
        if ids and ids != list(origin.selected_message_ids):
            require(False, 'origin_mismatch')


def request_signature(profile, *, method, route, raw, timestamp, nonce, operation,
                      version=VERSION, origin=None, kind=None):
    digest = hashlib.sha256(raw).hexdigest()
    if version == VERSION:
        envelope = [REQUEST_PURPOSE, profile.key_id, profile.domain, profile.environment,
                    profile.principal, profile.actor, profile.numeric_user_id, method,
                    route, timestamp, nonce, operation, digest]
    else:
        require(version == VERSION_2 and origin is not None and kind in {'question', 'change'},
                'request_kind_invalid')
        envelope = [REQUEST_PURPOSE_V2, profile.key_id, profile.domain, profile.environment,
                    profile.installation, profile.principal, profile.actor, profile.numeric_user_id,
                    method, route, timestamp, nonce, operation, kind, origin.wire(), digest]
    return hmac.new(profile.secret, packed(envelope), hashlib.sha256).hexdigest()


def request_headers(profile, *, method, route, raw, operation='', now, nonce=None,
                    version=VERSION, origin=None, kind=None):
    checked_body(method, route, raw, profile, operation, version=version, kind=kind)
    nonce = secrets.token_hex(16) if nonce is None else nonce
    require(isinstance(nonce, str) and NONCE.fullmatch(nonce), 'nonce_invalid')
    timestamp = str(int(now))
    require(re.fullmatch(r'[0-9]{1,12}', timestamp), 'timestamp_invalid')
    signature = request_signature(profile, method=method, route=route, raw=raw, timestamp=timestamp,
                                  nonce=nonce, operation=operation, version=version, origin=origin, kind=kind)
    headers = dict(zip(HEADER_NAMES, (version, profile.key_id, profile.domain, profile.environment,
                                      timestamp, nonce, operation, signature)))
    if version == VERSION_2:
        require(isinstance(origin, RequestOrigin), 'origin_invalid')
        headers['X-MiniMoi-Installation'] = origin.installation
        headers['X-MiniMoi-Request-Kind'] = kind
        headers['X-MiniMoi-Origin'] = packed(origin.wire()).decode('utf-8')
    headers['Accept'] = 'application/json'
    if method in {'POST', 'PATCH'}:
        headers['Content-Type'] = 'application/json'
    return headers


def response_signature(profile, *, nonce, status, raw, version=VERSION):
    require(isinstance(nonce, str) and NONCE.fullmatch(nonce), 'nonce_invalid')
    require(type(status) is int and 100 <= status <= 599, 'status_invalid')
    require(isinstance(raw, bytes) and len(raw) <= MAX_RESPONSE, 'response_bound', 413)
    if version == VERSION:
        prefix = packed([RESPONSE_PURPOSE, profile.key_id, profile.domain, profile.environment,
                         profile.principal, profile.actor, profile.numeric_user_id, nonce, status])
    else:
        require(version == VERSION_2, 'status_invalid')
        prefix = packed([RESPONSE_PURPOSE_V2, profile.key_id, profile.domain, profile.environment,
                         profile.installation, profile.principal, profile.actor, profile.numeric_user_id,
                         nonce, status])
    return hmac.new(profile.secret, prefix + b'\n' + raw, hashlib.sha256).hexdigest()


def verify_response(profile, *, nonce, status, raw, signature, version=VERSION):
    require(isinstance(signature, str) and SIGNATURE.fullmatch(signature), 'response_signature_invalid', 401)
    require(hmac.compare_digest(signature, response_signature(profile, nonce=nonce, status=status, raw=raw,
                                                              version=version)),
            'response_signature_invalid', 401)


def tutor_signed_routes(domain):
    """Version-2 tutor routes. Save, recover and stop are POST changes; Find and Open share
    the POST question; practice and word lookup are GET questions. A stop names the
    turn it ends and no messages. A word asked by its text is a POST question, so the
    owner's word stands in no address.

    The receiver names each one. The list of names grants none. Version 1 is not on this table.
    """
    require(domain in {'german', 'portuguese'}, 'route_invalid')
    base = '/internal/domain-api/v1/' + domain + '/tutor'
    only_v2 = frozenset({VERSION_2})
    post = frozenset({'POST'})
    get = frozenset({'GET'})
    asked = RouteRule('question', only_v2, post, conversation=True)
    change = RouteRule('change', only_v2, post, conversation=True, selected_messages=True)
    lookup = RouteRule('question', only_v2, get, conversation=True)
    return RouteTable({
        base + '/exchanges/query': asked,
        base + '/exchanges': change,
        base + '/exchanges/recover': change,
        base + '/stops': RouteRule('change', only_v2, post, conversation=True),
        base + '/words/by-text/query': asked,
    }, (
        (re.compile(re.escape(base) + r'/practice/[A-Za-z0-9_-]{1,80}/[A-Za-z0-9_-]{1,80}'), lookup),
        (re.compile(re.escape(base) + r'/words/[A-Za-z0-9_-]{1,80}'), lookup),
    ))


def source_signed_routes(domain):
    """The one route a partner's host serves a tutor. It names no conversation: the ids are in the body."""
    require(domain in {'german', 'portuguese'}, 'route_invalid')
    return RouteTable({'/internal/domain-api/v1/' + domain + '/sources':
                       RouteRule('question', frozenset({VERSION_2}), frozenset({'POST'}))})
