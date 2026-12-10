"""Disabled-by-default, route-local guard for the pinned LiteLLM Messages path.

No spending authority lives here. A broker must first commit its existing DB
receipt. This is an additional one-attempt wire boundary inside the gateway.
Actual pinned-container qualification is mandatory; pure tests are insufficient.
"""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlsplit

try:
    from litellm.integrations.custom_logger import CustomLogger
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler
except ImportError:
    # Importable for pure tests; these bases never qualify an installed gateway.
    class CustomLogger:
        pass
    class AsyncHTTPHandler:
        pass

ROUTE = 'minimoi-agent-paid-once'
MODEL = 'claude-haiku-5-5'
OPTIONS = {'stream': False, 'service_tier': 'standard_only', 'inference_geo': 'global',
           'thinking': {'type': 'disabled'}, 'output_config': {'effort': 'low'}}
MAX_BODY = 66560
MAX_RESPONSE = 1048576
_state = ContextVar('minimoi_paid_once_state', default=None)


class GuardRefused(ValueError):
    def __init__(self):
        super().__init__('paid_gateway_guard_refused')


def require(ok):
    if not ok:
        raise GuardRefused()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def fingerprint(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result
    require(type(raw) in (bytes, str) and len(raw) <= MAX_BODY)
    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: require(False))
    except (ValueError, TypeError, RecursionError):
        raise GuardRefused() from None


@dataclass(frozen=True)
class Policy:
    image_digest: str
    config_digest: str
    runtime_digest: str
    key_digest: str
    guard_digest: str
    upstream: str = 'https://api.anthropic.com/v1/messages'
    mode: str = 'production'

    def __post_init__(self):
        require(all(type(v) is str and re.fullmatch('[a-f0-9]{64}', v) for v in
                    (self.image_digest, self.config_digest, self.runtime_digest,
                     self.key_digest, self.guard_digest)))
        require(self.mode in ('production', 'isolated-qualification'))
        if self.mode == 'production':
            require(self.upstream == 'https://api.anthropic.com/v1/messages')
        else:
            u = urlsplit(self.upstream)
            require(u.scheme == 'http' and u.hostname in ('127.0.0.1', 'fake-upstream')
                    and u.path == '/v1/messages' and not u.query and not u.fragment
                    and not u.username and not u.password)

    def measured_config(self):
        # No circular self-hash, secret, or broker/profile digest.
        return fingerprint({'schema': 'minimoi.paid.gateway.guard.v1',
            'image': self.image_digest, 'runtime': self.runtime_digest,
            'key_policy': {'key_digest': self.key_digest, 'models': [ROUTE],
                           'routes': ['/v1/messages']},
            'guard': self.guard_digest, 'upstream': self.upstream,
            'mode': self.mode, 'options': OPTIONS, 'response_schema': 'standard-text.v2'})


@dataclass(repr=False)
class Attempt:
    policy: Policy
    native_body: dict
    headers: dict
    deadline: float
    owner: object
    attempted: bool = False
    installed: bool = False
    response_id: str | None = None
    lock: object = field(default_factory=threading.Lock)


class OneShotHTTP(AsyncHTTPHandler):
    """The native Messages handler accepts this installed-base subclass.

    No shared vendor HTTP client, retries or redirects. The same Attempt survives
    vendor callbacks/thread-pool dispatch and every attempted retry.
    """
    def __init__(self, attempt):
        self._attempt = attempt

    async def post(self, url, *, headers, data, stream=False, logging_obj=None, timeout=None, **extra):
        import httpx
        a = self._attempt
        require(_state.get() is a and not extra and stream is False and str(url) == a.policy.upstream)
        body = strict_json(data)
        require(type(body) is dict)
        # The only allowed repair addresses the verified 1.106.6 field filter.
        require(body.get('service_tier', 'standard_only') == 'standard_only')
        body['service_tier'] = 'standard_only'
        require(body == a.native_body)
        require(type(headers) is dict and headers.get('anthropic-version') == '2023-06-01')
        require(not any(str(k).lower() in ('anthropic-beta', 'authorization', 'proxy-authorization')
                        for k in headers))
        a.owner._check_runtime()
        # HTTPX otherwise advertises compression by default. Strip any casing
        # variant before setting the single supported response encoding.
        headers = {k: v for k, v in headers.items() if str(k).lower() != 'accept-encoding'}
        headers['Accept-Encoding'] = 'identity'
        with a.lock:
            require(not a.attempted)
            a.attempted = True  # Irreversible, before any transmitting await.
        remaining = a.deadline - time.monotonic()
        require(remaining > 0)
        try:
            async with asyncio.timeout(remaining):
                async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(retries=0),
                        follow_redirects=False, trust_env=False, timeout=remaining) as client:
                    require(time.monotonic() < a.deadline)
                    async with client.stream('POST', url, headers=headers, content=encoded(body)) as response:
                        chunks = bytearray()
                        async for chunk in response.aiter_raw():
                            require(len(chunks) + len(chunk) <= MAX_RESPONSE)
                            chunks.extend(chunk)
                        require(response.headers.get('content-encoding', 'identity') == 'identity')
                        rid = response.headers.get('request-id', '')
                        if re.fullmatch('[A-Za-z0-9_.:-]{1,200}', rid):
                            a.response_id = rid
                        # Preserve error status so the installed handler reports it;
                        # a vendor retry hits the irreversible Attempt flag.
                        return httpx.Response(response.status_code, headers=response.headers,
                            content=bytes(chunks), request=response.request)
        except (OSError, ValueError, TimeoutError, httpx.HTTPError):
            raise GuardRefused() from None


def runtime_projection(router, callbacks):
    """Conservative nonsecret effective config; unknown objects fail closed."""
    require(router is not None)
    selected = router.get_model_list(model_name=ROUTE)
    require(type(selected) is list and len(selected) == 1)
    item = selected[0]
    require(item.get('model_name') == ROUTE)
    params = dict(item['litellm_params'])
    require(params.get('model') == 'anthropic/' + MODEL)
    require(type(params.get('api_key')) is str and bool(params['api_key']))
    params['api_key'] = '<gateway-held>'  # Never expose/hash actual credentials.
    result = {'deployment': {**item, 'litellm_params': params},
        'router': {name: getattr(router, name, None) for name in
            ('num_retries', 'retry_policy', 'model_group_retry_policy', 'fallbacks',
             'context_window_fallbacks', 'content_policy_fallbacks', 'default_litellm_params',
             'cache_responses', 'model_group_alias')},
        'callbacks': [type(cb).__module__ + '.' + type(cb).__qualname__ for cb in callbacks]}
    require(result['router']['num_retries'] == 0 and not result['router']['cache_responses'])
    # All fields must be ordinary JSON. Credentials may occur only in the one
    # explicitly redacted deployment field, not dynamic defaults or metadata.
    def safe(value):
        if type(value) is dict:
            for k, v in value.items():
                require(type(k) is str)
                if any(word in k.lower() for word in ('api_key', 'secret', 'password', 'authorization')):
                    require(k == 'api_key' and v == '<gateway-held>')
                safe(v)
        elif type(value) is list:
            for v in value: safe(v)
        else:
            require(value is None or type(value) in (str, int, float, bool))
    safe(result)
    encoded(result)
    return result


class PaidOnceGuard(CustomLogger):
    def __init__(self, policy=None):
        self.policy = policy

    def _check_runtime(self):
        import litellm
        from litellm.proxy.proxy_server import llm_router
        p = self.policy
        require(type(p) is Policy and hashlib.sha256(Path(__file__).read_bytes()).hexdigest() == p.guard_digest)
        require(p.measured_config() == p.config_digest)
        require(fingerprint(runtime_projection(llm_router, litellm.callbacks)) == p.runtime_digest)

    def _auth(self, auth):
        p = self.policy
        require(type(p) is Policy and getattr(auth, 'api_key', None) == p.key_digest
                and getattr(auth, 'models', None) == [ROUTE]
                and getattr(auth, 'allowed_routes', None) == ['/v1/messages']
                and getattr(auth, 'request_route', None) == '/v1/messages')

    def _selected_paid(self, kwargs):
        # A generic key may try the deployment ID or underlying provider model
        # instead of the public alias. Inspect the actual selected deployment.
        from litellm.proxy.proxy_server import llm_router
        deployments = llm_router.get_model_list(model_name=ROUTE)
        ids = {row.get('model_info', {}).get('id') for row in deployments or []}
        ids.discard(None)
        return kwargs.get('model_info', {}).get('id') in ids

    async def async_pre_call_hook(self, user_api_key_dict, cache, data, call_type):
        _state.set(None)
        auth = user_api_key_dict
        dedicated = self.policy is not None and getattr(auth, 'api_key', None) == self.policy.key_digest
        if data.get('model') != ROUTE and not dedicated:
            return None  # Unrelated routes retain their existing behavior.
        self._auth(auth)
        self._check_runtime()
        require(data.get('model') == ROUTE and call_type == 'anthropic_messages')
        original = data.get('proxy_server_request')
        require(type(original) is dict and original.get('method') == 'POST'
                and urlsplit(original.get('url', '')).path == '/v1/messages')
        snapshot = original.get('body')
        require(type(snapshot) is dict and not original.get('credential_fields'))
        # The installed proxy snapshots after injecting logging metadata. These
        # fields are not provider options; exact native-wire validation remains
        # authoritative. Reject every other unknown body field.
        internal = {'metadata', 'litellm_metadata', 'litellm_call_id', 'user'}
        body = {k: v for k, v in snapshot.items() if k not in internal}
        allowed = {'model', 'messages', 'system', 'max_tokens'} | set(OPTIONS)
        require(set(body) <= allowed and body.get('model') == ROUTE
                and all(body.get(k) == v and type(body.get(k)) is type(v) for k, v in OPTIONS.items()))
        require(type(body.get('max_tokens')) is int and 0 < body['max_tokens'] <= 4096)
        messages = body.get('messages')
        require(type(messages) is list and 0 < len(messages) <= 256)
        require(all(type(m) is dict and set(m) == {'role', 'content'}
                    and m['role'] in ('user', 'assistant') and type(m['content']) is str for m in messages))
        require(messages[0]['role'] == messages[-1]['role'] == 'user')
        require('system' not in body or type(body['system']) is str)
        require(len(encoded(body)) <= MAX_BODY)
        headers = {str(k).lower(): v for k, v in original.get('headers', {}).items()}
        require(headers.get('anthropic-version') == '2023-06-01')
        correlation = {}
        for name in ('operation', 'profile', 'request', 'config'):
            value = headers.get('x-minimoi-paid-' + name)
            require(type(value) is str and re.fullmatch('[A-Za-z0-9:-]{1,100}', value))
            correlation['x-minimoi-paid-' + name] = value
        require(correlation['x-minimoi-paid-config'] == self.policy.config_digest)
        native = {**body, 'model': MODEL}
        # Copies prevent later mutable callback data from changing the expectation.
        a = Attempt(self.policy, strict_json(encoded(native)), correlation, time.monotonic() + 25, self)
        _state.set(a)
        from litellm.constants import RETURN_RAW_MODEL_NAME_METADATA_KEY
        data.setdefault('litellm_metadata', {})[RETURN_RAW_MODEL_NAME_METADATA_KEY] = True
        data.update({'drop_params': False, 'num_retries': 0, 'max_retries': 0,
                     'disable_fallbacks': True, 'fallbacks': [], 'context_window_fallbacks': [],
                     'content_policy_fallbacks': [], 'caching': False})
        return data

    async def async_pre_call_deployment_hook(self, kwargs, call_type):
        a = _state.get()
        if a is None:
            require(kwargs.get('model') != ROUTE
                    and kwargs.get('litellm_metadata', {}).get('model_group') != ROUTE
                    and not self._selected_paid(kwargs))
            return None
        require(type(a) is Attempt and a.owner is self)
        self._check_runtime()
        require(getattr(call_type, 'value', call_type) in ('anthropic_messages', 'aanthropic_messages'))
        require(kwargs.get('model') == 'anthropic/' + MODEL and self._selected_paid(kwargs) and not a.attempted)
        with a.lock:
            require(not a.installed)
            a.installed = True
        result = dict(kwargs)
        result.update({'client': OneShotHTTP(a), 'drop_params': False, 'max_retries': 0})
        return result

    async def async_post_call_response_headers_hook(self, data, user_api_key_dict, response,
                                                     request_headers=None, litellm_call_info=None):
        a = _state.get()
        if a is None or a.owner is not self:
            return None
        self._auth(user_api_key_dict)
        require(a.attempted and a.response_id is not None)
        return {**a.headers, 'x-minimoi-paid-image': a.policy.image_digest, 'request-id': a.response_id}


# No permissive environment/config default. An operator-reviewed startup wiring
# must construct a Policy, qualify it, then explicitly supply it to this instance.
paid_once_guard = PaidOnceGuard()
