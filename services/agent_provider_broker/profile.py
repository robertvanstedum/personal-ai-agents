"""Conservative one-invocation request envelope, NOT spending authorization.

Profiles are trusted operator configuration, backed by independently retained
provider/pricing qualification. A model name, declared price or successful unit
test cannot establish that qualification. No concrete model/profile is enabled.

Charge exposure uses the provider's qualified FULL maximum input-context bound,
not an estimated tokenizer or text length. Output has a fixed maximum. The
profile must establish that these ceilings/rates include ALL billable dimensions;
tools, cache directives, media, beta features and automatic fallback are excluded.
Existing dispatcher allocation and action receipts still own admission/dispatch.
In particular, paid work must never be passed as a zero_spend grant operation.
"""
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from decimal import Context, Decimal, InvalidOperation, localcontext
import json
import ipaddress
import re

from core.canonical_json import canonical_bytes, digest


class ProfileRefused(ValueError):
    pass


def require(value):
    if not value:
        raise ProfileRefused('provider_profile_or_request_refused')


def dollars(value):
    # Operator decimal strings only: no float rounding, NaN, infinity or exponent.
    require(type(value) is str and re.fullmatch(r'(?:0|[1-9][0-9]{0,8})(?:\.[0-9]{1,9})?',value))
    try:
        result=Decimal(value)
    except InvalidOperation:
        raise ProfileRefused('provider_profile_or_request_refused') from None
    return result


@dataclass(frozen=True)
class GatewayBinding:
    """Operator-pinned private gateway; credentials are never profile data.

    A binding is configuration, NOT proof the pinned gateway enforces it. The
    independent observed qualification must cover its actual image/configuration,
    key policy, schema, price evidence and upstream request-count trials.
    """
    address: str
    port: int
    image_digest: str
    config_digest: str
    key_policy_digest: str
    transport_digest: str
    low_input_usd_per_million: str
    low_output_usd_per_million: str
    tls_server_name: str | None = None
    route: str = 'minimoi-agent-paid-once'
    api_version: str = '2023-06-01'
    response_schema: str = 'minimoi.anthropic.standard-text.v2'
    input_price_threshold: int = 100000

    def __post_init__(self):
        require(type(self.address) is str)
        try:
            address = ipaddress.ip_address(self.address)
        except (ValueError,TypeError):
            require(False)
        require(address.is_private and not address.is_unspecified
                and not address.is_multicast and not address.is_link_local)
        require(type(self.port) is int and 0 < self.port < 65536)
        for value in (self.image_digest,self.config_digest,self.key_policy_digest,self.transport_digest):
            require(type(value) is str and re.fullmatch('[0-9a-f]{64}',value))
        require(self.tls_server_name is None or type(self.tls_server_name) is str
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,251}[A-Za-z0-9]',self.tls_server_name))
        require(self.route == 'minimoi-agent-paid-once' and self.api_version == '2023-06-01'
                and self.response_schema == 'minimoi.anthropic.standard-text.v2'
                and type(self.input_price_threshold) is int and self.input_price_threshold == 100000)
        require(dollars(self.low_input_usd_per_million)>0 and dollars(self.low_output_usd_per_million)>0)

    @property
    def wire_options(self):
        return {'stream':False,'service_tier':'standard_only','inference_geo':'global',
                'thinking':{'type':'disabled'},'output_config':{'effort':'low'}}


@dataclass(frozen=True)
class Profile:
    profile_id: str
    model: str
    qualification_ref: str
    evidence_sha256: str
    expires_at: datetime
    maximum_input_tokens: int
    maximum_output_tokens: int
    input_usd_per_million: str
    output_usd_per_million: str
    maximum_request_bytes: int = 65536
    gateway: GatewayBinding | None = None

    def __post_init__(self):
        for value in (self.profile_id,self.model,self.qualification_ref):
            require(type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,200}',value))
        require(type(self.evidence_sha256) is str and re.fullmatch('[0-9a-f]{64}',self.evidence_sha256))
        require(isinstance(self.expires_at,datetime) and self.expires_at.utcoffset() is not None)
        for value,cap in ((self.maximum_input_tokens,2000000),(self.maximum_output_tokens,100000),
                          (self.maximum_request_bytes,1024*1024)):
            require(type(value) is int and 0<value<=cap)
        require(dollars(self.input_usd_per_million)>0 and dollars(self.output_usd_per_million)>0)
        if self.gateway is not None:
            require(type(self.gateway) is GatewayBinding and self.model == 'claude-haiku-5-5'
                    and self.maximum_input_tokens == 1000000 and self.maximum_output_tokens <= 4096
                    and self.maximum_request_bytes <= 65536)
            require(dollars(self.gateway.low_input_usd_per_million) <= dollars(self.input_usd_per_million)
                    and dollars(self.gateway.low_output_usd_per_million) <= dollars(self.output_usd_per_million))

    def usage_usd(self, input_tokens, output_tokens):
        i, o = self.input_usd_per_million, self.output_usd_per_million
        if self.gateway and input_tokens <= self.gateway.input_price_threshold:
            i, o = self.gateway.low_input_usd_per_million, self.gateway.low_output_usd_per_million
        with localcontext(Context(prec=50,Emin=-999999,Emax=999999)):
            return (Decimal(input_tokens)*dollars(i)+Decimal(output_tokens)*dollars(o))/Decimal(1000000)

    @property
    def maximum_usd(self):
        # Bounded operands need fewer than 32 digits. Do not inherit caller
        # precision, exponent limits or traps when establishing a charge ceiling.
        with localcontext(Context(prec=50, Emin=-999999, Emax=999999)):
            return (Decimal(self.maximum_input_tokens)*dollars(self.input_usd_per_million)
                    +Decimal(self.maximum_output_tokens)*dollars(self.output_usd_per_million))/Decimal(1000000)

    @property
    def fingerprint(self):
        values=asdict(self)
        values['expires_at']=self.expires_at.astimezone(timezone.utc).isoformat()
        # A profile is specific to this protocol and excludes all other features.
        if self.gateway is None:
            values.pop('gateway')  # Retain the historical synthetic fingerprint.
            values.update(provider='anthropic.messages',api_version='2023-06-01',
                          endpoint='https://api.anthropic.com/v1/messages',retry_count=0)
        else:
            values.update(provider='minimoi.gateway.anthropic.messages',path='/v1/messages',
                          wire_options=self.gateway.wire_options,retry_count=0,fallback_count=0)
        return digest(values)


@dataclass(frozen=True)
class Envelope:
    profile_digest: str
    request_digest: str
    request_bytes: bytes
    maximum_usd: Decimal
    # One fixed key per dispatcher item, stable across generations/reclaims.
    effect_key: str = 'api-call-1'


def prepare(profile,raw,*,allocation_usd,now,qualified):
    """Pure preflight. Caller must later recheck under actual admission locks.

    qualified(profile_digest, qualification_ref, now) is a trusted authority
    callback, never supplied by an agent or request. A True result here is not a
    durable reservation; provider send is absent from this module deliberately.
    """
    require(type(profile) is Profile and type(raw) is bytes and callable(qualified))
    require(isinstance(now,datetime) and now.utcoffset() is not None and now<profile.expires_at)
    allocation=dollars(allocation_usd)
    require(0<profile.maximum_usd<=allocation<=Decimal('2'))
    require(0<len(raw)<=profile.maximum_request_bytes)
    def pairs(items):
        result={}
        for key,value in items:
            require(key not in result)
            result[key]=value
        return result
    try:
        body=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,
                        parse_constant=lambda _:(_ for _ in ()).throw(ProfileRefused('provider_profile_or_request_refused')))
    except (UnicodeError,ValueError,RecursionError):
        raise ProfileRefused('provider_profile_or_request_refused') from None
    require(type(body) is dict and set(body)<= {'model','messages','system','max_tokens'}
            and {'model','messages','max_tokens'}<=set(body))
    require(body['model']==profile.model and type(body['max_tokens']) is int
            and 0<body['max_tokens']<=profile.maximum_output_tokens)
    require(type(body['messages']) is list and 0<len(body['messages'])<=128)
    if 'system' in body:
        require(type(body['system']) is str)
    for message in body['messages']:
        require(type(message) is dict and set(message)=={'role','content'}
                and message['role'] in ('user','assistant') and type(message['content']) is str
                and bool(message['content']))
    if profile.gateway is not None:
        require(body['messages'][0]['role']=='user' and body['messages'][-1]['role']=='user')
    # Re-encode strict parsed data; no URL/header/credential/request option survives.
    try:
        encoded=canonical_bytes(body)
    except (UnicodeError,ValueError):
        raise ProfileRefused('provider_profile_or_request_refused') from None
    require(len(encoded)<=profile.maximum_request_bytes)
    require(qualified(profile.fingerprint,profile.qualification_ref,now) is True)
    return Envelope(profile.fingerprint,digest(body),encoded,profile.maximum_usd)
