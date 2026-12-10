"""Bounded response interpretation, not provider qualification or authorization.

Only the retained, qualified text-only Messages profile is understood. Unknown
billing fields, incomplete bodies and errors cannot establish zero usage. There
is no network access here and no ordinary worker ingress to this parser's result.

Legacy profiles retain the minimal synthetic vocabulary. Gateway profiles use
an explicit richer standard-text schema. Neither schema becomes qualified merely
by parsing fixtures: actual pinned gateway/provider observation is still needed.
"""
import hashlib
import json
from .profile import Profile

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_TEXT_BYTES = 128 * 1024


class ResponseUnknown(ValueError):
    pass


def require(ok):
    if not ok:
        raise ResponseUnknown('paid_response_unverified')


def interpret(profile, raw, *, request_max_tokens):
    """Return bounded evidence derived from bytes supplied by trusted transport.

This does not authenticate those bytes. Only the broker's local observation
composition may call the durable writer; never expose it on a worker endpoint.
"""
    require(type(profile) is Profile and type(raw) is bytes and 0 < len(raw) <= MAX_RESPONSE_BYTES)
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result)
            result[key] = value
        return result
    try:
        body = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
            parse_constant=lambda _: require(False))
        base = {'id','type','role','model','content','stop_reason','stop_sequence','usage'}
        extras = {'container','context_management','diagnostics','stop_details'} if profile.gateway else set()
        require(type(body) is dict and base <= set(body) <= base|extras)
        require(all(body[k] is None for k in extras & set(body)))
        require(type(body['id']) is str and 0 < len(body['id']) <= 200)
        require(body['type'] == 'message' and body['role'] == 'assistant' and body['model'] == profile.model)
        stops = ('end_turn','max_tokens','refusal') if profile.gateway else ('end_turn','max_tokens')
        require(body['stop_reason'] in stops and body['stop_sequence'] is None)
        content = body['content']
        require(type(content) is list and (0 if profile.gateway else 1) <= len(content) <= 128)
        require(all(type(x) is dict and {'type','text'} <= set(x) <=
                    ({'type','text','citations'} if profile.gateway else {'type','text'})
                    and x['type'] == 'text' and type(x['text']) is str
                    and x.get('citations') in (None,[]) for x in content))
        text = ''.join(x['text'] for x in content)
        require((profile.gateway is not None or bool(text)) and len(text.encode('utf-8')) <= MAX_TEXT_BYTES)
        usage = body['usage']
        require(type(usage) is dict)
        if profile.gateway:
            required = {'input_tokens','output_tokens','cache_creation_input_tokens',
                        'cache_read_input_tokens','service_tier'}
            optional = {'cache_creation','server_tool_use','inference_geo','speed','output_tokens_details','total_tokens'}
            require(required <= set(usage) <= required|optional)
            require(usage['service_tier']=='standard' and usage.get('speed','standard')=='standard'
                    and usage.get('inference_geo','global')=='global')
            for field in ('cache_creation_input_tokens','cache_read_input_tokens'):
                require(type(usage[field]) is int and usage[field] == 0)
            for field, keys in (
                ('cache_creation',{'ephemeral_1h_input_tokens','ephemeral_5m_input_tokens'}),
                ('server_tool_use',{'web_fetch_requests','web_search_requests'}),
                ('output_tokens_details',{'thinking_tokens'})):
                if field in usage and usage[field] is not None:
                    require(type(usage[field]) is dict and set(usage[field]) == keys
                            and all(type(v) is int and v == 0 for v in usage[field].values()))
        else:
            require(set(usage) == {'input_tokens','output_tokens'})
        i, o = usage['input_tokens'], usage['output_tokens']
        require(type(i) is int and 0 < i <= profile.maximum_input_tokens)
        require(type(request_max_tokens) is int and 0 < request_max_tokens <= profile.maximum_output_tokens)
        require(type(o) is int and (0 if profile.gateway else 1) <= o <= request_max_tokens)
        if profile.gateway and 'total_tokens' in usage:
            # Version 2 recognizes LiteLLM's derived counter, never as a price input.
            require(type(usage['total_tokens']) is int and usage['total_tokens'] == i + o)
        amount = profile.usage_usd(i,o)
        require(amount <= profile.maximum_usd)
    except (ValueError, TypeError, UnicodeError, RecursionError, KeyError):
        raise ResponseUnknown('paid_response_unverified') from None
    return {'response_digest':hashlib.sha256(raw).hexdigest(), 'provider_id':body['id'],
            'model':profile.model, 'input_tokens':i, 'output_tokens':o,
            'amount':format(amount,'f'), 'output_text':text, 'stop_reason':body['stop_reason'],
            'task_status':'completed' if body['stop_reason']=='end_turn' and text.strip() else 'failed'}
