"""Request boundaries do not authorize provider execution."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json

import pytest

from services.agent_provider_broker.profile import Profile, ProfileRefused, prepare


NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


def profile():
    return Profile('test', 'test-model', 'observed-test', 'a' * 64,
                   NOW + timedelta(minutes=10), 200000, 10000, '3', '15')


def body():
    return {'model': 'test-model', 'max_tokens': 10,
            'messages': [{'role': 'user', 'content': 'Hello'}]}


def check(raw=None, **kwargs):
    options = dict(allocation_usd='2', now=NOW, qualified=lambda *args: True)
    options.update(kwargs)
    return prepare(profile(), json.dumps(body()).encode() if raw is None else raw, **options)


def test_full_ceiling_not_requested_output_or_text_estimate():
    envelope = check()
    assert envelope.maximum_usd == Decimal('0.75')
    assert envelope.effect_key == 'api-call-1'
    assert check(json.dumps(body(), indent=4).encode()) == envelope
    with pytest.raises(ProfileRefused):
        check(allocation_usd='0.749999999')


def test_ceiling_is_exact_even_under_low_precision_caller():
    candidate = replace(profile(), input_usd_per_million='3.000000001')
    with localcontext() as context:
        context.prec = 6
        assert candidate.maximum_usd == Decimal('0.7500000002')
        with pytest.raises(ProfileRefused):
            prepare(candidate, json.dumps(body()).encode(), allocation_usd='0.75',
                    now=NOW, qualified=lambda *args: True)


@pytest.mark.parametrize('value', ['2.000000001', 'NaN', 'Infinity', '1e0', '-1', 2.0, True])
def test_invalid_or_over_cap_allocation(value):
    with pytest.raises(ProfileRefused):
        check(allocation_usd=value)


@pytest.mark.parametrize('key,value', [('tools', []), ('stream', True), ('metadata', {}),
                                     ('thinking', {}), ('betas', []), ('url', 'https://elsewhere')])
def test_unqualified_features_refused(key, value):
    request = body()
    request[key] = value
    with pytest.raises(ProfileRefused):
        check(json.dumps(request).encode())


@pytest.mark.parametrize('raw', [b'{"model":"a","model":"b"}', b'{"x":NaN}',
                               b'\xff', b'[]', b'{', b''])
def test_malformed_or_ambiguous_input(raw):
    with pytest.raises(ProfileRefused):
        check(raw)


@pytest.mark.parametrize('value', [False, None, 1, 'true'])
def test_qualification_must_be_explicit_true(value):
    with pytest.raises(ProfileRefused):
        check(qualified=lambda *args: value)


def test_exact_expiry_and_bound_qualification():
    with pytest.raises(ProfileRefused):
        check(now=profile().expires_at)
    observed = []
    def qualify(*args):
        observed.append(args)
        return True
    check(qualified=qualify)
    assert observed == [(profile().fingerprint, 'observed-test', NOW)]
    assert replace(profile(), input_usd_per_million='4').fingerprint != profile().fingerprint


@pytest.mark.parametrize('mutation', ['media', 'tokens', 'model', 'role', 'surrogate'])
def test_content_boundaries(mutation):
    request = body()
    if mutation == 'media':
        request['messages'][0]['content'] = [{'type': 'image', 'source': {}}]
    elif mutation == 'tokens':
        request['max_tokens'] = True
    elif mutation == 'model':
        request['model'] = 'unqualified'
    elif mutation == 'role':
        request['messages'][0]['role'] = 'system'
    else:
        request['messages'][0]['content'] = '\ud800'
    with pytest.raises(ProfileRefused):
        check(json.dumps(request).encode())
