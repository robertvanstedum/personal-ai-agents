"""Make the four staging tutor keys. Serves specs/door-first-part.md part J.

Each key lives in the caller's private folder and in that one receiver's
folder. A copied key would still verify: separate folders and a trusted host
are part of the proof. Secrets never go in a log, an error or an address.
Production keys are not made unless the caller names that environment.
"""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

from core import names
from core.domain_api.admission import TUTOR_VERBS, tutor_right
from core.domain_api.auth import KeyRegistry
from core.domain_api.contract import DomainError, KeyProfile, require, require_signed_environment
from core.domain_api.receiver import PARTNER_ACTORS, TUTOR_DOMAINS


def tutor_capabilities(domain, verbs=TUTOR_VERBS):
    return frozenset(tutor_right(domain, verb) for verb in verbs)


def encode_profile(profile: KeyProfile) -> dict:
    """Private-file shape. Callers must not print this dict."""
    return {
        'key_id': profile.key_id,
        'principal': profile.principal,
        'actor': profile.actor,
        'environment': profile.environment,
        'domain': profile.domain,
        'installation': profile.installation,
        'numeric_user_id': profile.numeric_user_id,
        'capabilities': sorted(profile.capabilities),
        'enabled': profile.enabled,
        'requests_per_minute': profile.requests_per_minute,
        'secret_hex': profile.secret.hex(),
    }


def decode_profile(value) -> KeyProfile:
    require(isinstance(value, dict), 'key_profile_invalid')
    secret_hex = value.get('secret_hex')
    require(isinstance(secret_hex, str) and len(secret_hex) >= 64, 'key_profile_invalid')
    try:
        secret = bytes.fromhex(secret_hex)
        caps = value.get('capabilities')
        require(isinstance(caps, list), 'key_profile_invalid')
        return KeyProfile(
            value['key_id'], value['principal'], value['actor'], value['environment'],
            value['domain'], frozenset(caps), secret, bool(value.get('enabled', True)),
            int(value.get('requests_per_minute', 60)), value.get('numeric_user_id'),
            value.get('installation'),
        )
    except (DomainError, KeyError, TypeError, ValueError):
        raise DomainError('key_profile_invalid') from None


def write_private(path: Path, document: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    payload = json.dumps(document, sort_keys=True, separators=(',', ':')).encode('utf-8')
    tmp = path.with_name(path.name + '.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, payload)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def caller_path(root, *, actor, domain, environment):
    return Path(root) / 'callers' / actor / (domain + '.' + environment + '.json')


def receiver_path(root, *, actor, domain, installation, environment):
    return Path(root) / 'receivers' / domain / installation / environment / (actor + '.json')


def make_tutor_profile(*, actor, domain, environment, installation, principal, numeric_user_id,
                       verbs=TUTOR_VERBS, secret=None):
    require(actor in PARTNER_ACTORS and domain in TUTOR_DOMAINS, 'key_profile_invalid')
    require_signed_environment(environment)
    try:
        names.require_installation(installation)
        names.require_principal(principal)
    except names.UnknownName:
        raise DomainError('key_profile_invalid') from None
    secret = secrets.token_bytes(32) if secret is None else secret
    return KeyProfile(
        actor + '-' + domain + '-' + environment, principal, actor, environment, domain,
        tutor_capabilities(domain, verbs), secret, True, 60, numeric_user_id, installation,
    )


def provision_tutor_keys(root, *, environment, installation, principal, numeric_user_id,
                         actors=PARTNER_ACTORS, domains=TUTOR_DOMAINS):
    """Write caller and receiver copies. Refuses an existing file. Changes no live key."""
    require_signed_environment(environment)
    root = Path(root)
    written = []
    for actor in sorted(actors):
        for domain in sorted(domains):
            caller = caller_path(root, actor=actor, domain=domain, environment=environment)
            receiver = receiver_path(root, actor=actor, domain=domain, installation=installation,
                                     environment=environment)
            require(not caller.exists() and not receiver.exists(), 'key_already_present')
            profile = make_tutor_profile(
                actor=actor, domain=domain, environment=environment, installation=installation,
                principal=principal, numeric_user_id=numeric_user_id)
            document = encode_profile(profile)
            write_private(caller, document)
            write_private(receiver, document)
            written.append({'actor': actor, 'domain': domain, 'key_id': profile.key_id,
                            'caller': str(caller), 'receiver': str(receiver)})
    return written


def load_receiver_profiles(root, *, domain, installation, environment, allowed_actors):
    """Load this receiver's keys only. A partner's caller folder is not read."""
    require(domain in TUTOR_DOMAINS, 'key_profile_invalid')
    require(isinstance(allowed_actors, (set, frozenset)) and allowed_actors <= PARTNER_ACTORS,
            'key_profile_invalid')
    profiles = []
    for actor in sorted(allowed_actors):
        path = receiver_path(root, actor=actor, domain=domain, installation=installation,
                             environment=environment)
        try:
            raw = path.read_bytes()
        except OSError:
            raise DomainError('key_unavailable', 403) from None
        profile = decode_profile(json.loads(raw.decode('utf-8')))
        require(profile.actor == actor and profile.domain == domain
                and profile.environment == environment
                and profile.installation == installation, 'key_profile_invalid')
        profiles.append(profile)
    return KeyRegistry(profiles)


def load_caller_profile(root, *, actor, domain, environment):
    path = caller_path(root, actor=actor, domain=domain, environment=environment)
    try:
        raw = path.read_bytes()
    except OSError:
        raise DomainError('key_unavailable', 403) from None
    profile = decode_profile(json.loads(raw.decode('utf-8')))
    require(profile.actor == actor and profile.domain == domain
            and profile.environment == environment, 'key_profile_invalid')
    return profile
