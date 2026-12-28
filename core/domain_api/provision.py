"""Make the staging keys between partners and tutors. Serves specs/door-first-part.md part J.

A partner's key lets it use a tutor. A tutor's key lets it ask one partner's
host one question, and nothing else.

Each key lives in the caller's private folder and in that one receiver's
folder. Keys are never placed under data/. A copied key would still verify:
separate folders and a trusted host are part of the proof. Secrets never go
in a log, an error or an address. Production keys are not made unless the
caller names that environment. Principal and owner number are required.
"""
from __future__ import annotations

import json
import os
import secrets
import stat
import time
from dataclasses import replace
from pathlib import Path

from core import names
from core.domain_api.admission import Caller, RightsStore, TUTOR_VERBS, _lock_for, tutor_right
from core.domain_api.auth import KeyRegistry
from core.domain_api.contract import DomainError, KeyProfile, require, require_signed_environment
from core.domain_api.receiver import PARTNER_ACTORS, TUTOR_DOMAINS


def tutor_capabilities(domain, verbs=TUTOR_VERBS):
    return frozenset(tutor_right(domain, verb) for verb in verbs)


def require_key_root(root):
    """Refuse a path inside the installation data folder."""
    resolved = Path(root).expanduser().resolve()
    require('data' not in resolved.parts, 'key_location_invalid')
    return resolved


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


def _require_private_file(path):
    try:
        mode = stat.S_IMODE(Path(path).stat().st_mode)
    except OSError:
        raise DomainError('key_profile_invalid') from None
    require(mode & 0o077 == 0, 'key_profile_invalid')


def decode_profile(value, path=None) -> KeyProfile:
    if path is not None:
        _require_private_file(path)
    require(isinstance(value, dict), 'key_profile_invalid')
    secret_hex = value.get('secret_hex')
    require(isinstance(secret_hex, str) and len(secret_hex) >= 64, 'key_profile_invalid')
    require('enabled' in value and type(value['enabled']) is bool, 'key_profile_invalid')
    require(type(value.get('requests_per_minute')) is int, 'key_profile_invalid')
    require(isinstance(value.get('principal'), str) and value['principal'], 'key_profile_invalid')
    require(type(value.get('numeric_user_id')) is int, 'key_profile_invalid')
    try:
        secret = bytes.fromhex(secret_hex)
        caps = value.get('capabilities')
        require(isinstance(caps, list), 'key_profile_invalid')
        return KeyProfile(
            value['key_id'], value['principal'], value['actor'], value['environment'],
            value['domain'], frozenset(caps), secret, value['enabled'],
            value['requests_per_minute'], value['numeric_user_id'],
            value.get('installation'),
        )
    except (DomainError, KeyError, TypeError, ValueError):
        raise DomainError('key_profile_invalid') from None


def write_private(path: Path, document: dict) -> None:
    path = Path(path)
    created = not path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    if created:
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
    require(isinstance(principal, str) and principal, 'key_profile_invalid')
    require(type(numeric_user_id) is int and numeric_user_id > 0, 'key_profile_invalid')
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


def _load_existing(path):
    try:
        raw = Path(path).read_bytes()
        return decode_profile(json.loads(raw.decode('utf-8')), path=path)
    except (DomainError, OSError, UnicodeError, json.JSONDecodeError, ValueError):
        raise DomainError('key_already_present') from None


def _pair_matches(existing, profile):
    return (existing.key_id == profile.key_id and existing.actor == profile.actor
            and existing.domain == profile.domain
            and existing.environment == profile.environment
            and existing.installation == profile.installation
            and existing.principal == profile.principal
            and existing.numeric_user_id == profile.numeric_user_id
            and existing.capabilities == profile.capabilities)


def _plan_pair(caller, receiver, profile):
    document = encode_profile(profile)
    c_exists, r_exists = caller.exists(), receiver.exists()
    if not c_exists and not r_exists:
        return document, True, True
    if c_exists and r_exists:
        left = _load_existing(caller)
        right = _load_existing(receiver)
        require(_pair_matches(left, profile) and _pair_matches(right, profile)
                and encode_profile(left) == encode_profile(right), 'key_already_present')
        return encode_profile(left), False, False
    existing = _load_existing(caller if c_exists else receiver)
    require(_pair_matches(existing, profile), 'key_already_present')
    return encode_profile(existing), not c_exists, not r_exists


def provision_tutor_keys(root, *, environment, installation, principal, numeric_user_id,
                         actors=PARTNER_ACTORS, domains=TUTOR_DOMAINS):
    """Write caller and receiver copies. Recovers a matching half pair.

    A complete matching pair is left in place during recovery. A second full
    setup is refused. Changes no live key.
    """
    require_signed_environment(environment)
    require(isinstance(principal, str) and principal, 'key_profile_invalid')
    require(type(numeric_user_id) is int and numeric_user_id > 0, 'key_profile_invalid')
    root = require_key_root(root)
    planned = []
    for actor in sorted(actors):
        for domain in sorted(domains):
            caller = caller_path(root, actor=actor, domain=domain, environment=environment)
            receiver = receiver_path(root, actor=actor, domain=domain, installation=installation,
                                     environment=environment)
            profile = make_tutor_profile(
                actor=actor, domain=domain, environment=environment, installation=installation,
                principal=principal, numeric_user_id=numeric_user_id)
            document, write_caller, write_receiver = _plan_pair(caller, receiver, profile)
            planned.append((profile, document, caller, receiver, write_caller, write_receiver))
    if not any(item[4] or item[5] for item in planned):
        raise DomainError('key_already_present')
    written = []
    for profile, document, caller, receiver, write_caller, write_receiver in planned:
        if write_caller:
            write_private(caller, document)
        if write_receiver:
            write_private(receiver, document)
        written.append({'actor': profile.actor, 'domain': profile.domain, 'key_id': profile.key_id,
                        'caller': str(caller), 'receiver': str(receiver)})
    return written


def load_receiver_profiles(root, *, domain, installation, environment, allowed_actors):
    """Load this receiver's keys only. A partner's caller folder is not read."""
    require(domain in TUTOR_DOMAINS, 'key_profile_invalid')
    require(isinstance(allowed_actors, (set, frozenset)) and allowed_actors <= PARTNER_ACTORS,
            'key_profile_invalid')
    root = Path(root)
    profiles = []
    for actor in sorted(allowed_actors):
        path = receiver_path(root, actor=actor, domain=domain, installation=installation,
                             environment=environment)
        try:
            raw = path.read_bytes()
        except OSError:
            raise DomainError('key_unavailable', 403) from None
        try:
            value = json.loads(raw.decode('utf-8'))
        except (UnicodeError, json.JSONDecodeError, ValueError):
            raise DomainError('key_profile_invalid') from None
        profile = decode_profile(value, path=path)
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
    try:
        value = json.loads(raw.decode('utf-8'))
    except (UnicodeError, json.JSONDecodeError, ValueError):
        raise DomainError('key_profile_invalid') from None
    profile = decode_profile(value, path=path)
    require(profile.actor == actor and profile.domain == domain
            and profile.environment == environment, 'key_profile_invalid')
    return profile


def source_right(domain):
    """The one right of a tutor's key at a partner's host."""
    require(domain in TUTOR_DOMAINS, 'right_invalid')
    return domain + '.source.ask'


def source_key_id(domain, seat, environment):
    return domain + '-asks-' + seat + '-' + environment


def source_caller_path(root, *, domain, seat, environment):
    """The tutor's own copy. Only that tutor mounts this folder."""
    return Path(root) / 'source-callers' / domain / (seat + '.' + environment + '.json')


def source_host_path(root, *, seat, domain, installation, environment):
    """The asked host's copy. Only that partner's host mounts this folder."""
    return Path(root) / 'source-hosts' / seat / installation / environment / (domain + '.json')


def _require_source_scope(seat, domain, installation, environment):
    require(seat in PARTNER_ACTORS and domain in TUTOR_DOMAINS, 'key_profile_invalid')
    require_signed_environment(environment)
    try:
        names.require_installation(installation)
    except names.UnknownName:
        raise DomainError('key_profile_invalid') from None


def _is_source_key(profile, *, domain, seat, installation, environment):
    return (profile.key_id == source_key_id(domain, seat, environment) and profile.actor == domain
            and profile.domain == domain and profile.environment == environment
            and profile.installation == installation
            and profile.capabilities == frozenset({source_right(domain)}))


def provision_source_keys(root, *, environment, installation, principal, numeric_user_id,
                          seats=PARTNER_ACTORS, domains=TUTOR_DOMAINS):
    """Write one key for each tutor and partner's host, in folders apart from the partners' keys.

    Every file is checked before the first is written. A half-written pair is
    completed, a complete set is refused, and no existing file is changed.
    """
    require(type(numeric_user_id) is int and numeric_user_id > 0, 'key_profile_invalid')
    try:
        names.require_principal(principal)
    except names.UnknownName:
        raise DomainError('key_profile_invalid') from None
    root = require_key_root(root)
    planned = []
    for domain in sorted(domains):
        for seat in sorted(seats):
            _require_source_scope(seat, domain, installation, environment)
            # One Find can need several questions, so this key has the highest rate a key may have.
            profile = KeyProfile(source_key_id(domain, seat, environment), principal, domain, environment, domain,
                                 frozenset({source_right(domain)}), secrets.token_bytes(32), True, 600,
                                 numeric_user_id, installation)
            tutor = source_caller_path(root, domain=domain, seat=seat, environment=environment)
            host = source_host_path(root, seat=seat, domain=domain, installation=installation,
                                    environment=environment)
            planned.append((profile.key_id, tutor, host, *_plan_pair(tutor, host, profile)))
    if not any(item[4] or item[5] for item in planned):
        raise DomainError('key_already_present')
    rows = []
    for key_id, tutor, host, document, write_tutor, write_host in planned:
        if write_tutor:
            write_private(tutor, document)
        if write_host:
            write_private(host, document)
        rows.append({'key_id': key_id, 'caller': str(tutor), 'receiver': str(host)})
    return rows


def _load_private(path):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        raise DomainError('key_unavailable', 403) from None
    try:
        value = json.loads(raw.decode('utf-8'))
    except (UnicodeError, json.JSONDecodeError, ValueError):
        raise DomainError('key_profile_invalid') from None
    return decode_profile(value, path=path)


def load_source_caller(root, *, domain, seat, installation, environment):
    """The tutor's key for one host. A partner's key put in its place is refused."""
    _require_source_scope(seat, domain, installation, environment)
    profile = _load_private(source_caller_path(root, domain=domain, seat=seat, environment=environment))
    require(_is_source_key(profile, domain=domain, seat=seat, installation=installation, environment=environment),
            'key_profile_invalid')
    return profile


def load_source_host_keys(root, *, seat, installation, environment, domains=TUTOR_DOMAINS):
    """The keys of the tutors that may ask this host. Another host's folder is never read."""
    profiles = []
    for domain in sorted(domains):
        _require_source_scope(seat, domain, installation, environment)
        profile = _load_private(source_host_path(root, seat=seat, domain=domain, installation=installation,
                                                 environment=environment))
        require(_is_source_key(profile, domain=domain, seat=seat, installation=installation,
                               environment=environment), 'key_profile_invalid')
        profiles.append(profile)
    return KeyRegistry(profiles)


def rights_path(root, *, domain, installation, environment):
    """The one tutor's rights folder. Only that tutor mounts it, and it must be able to write its lock there."""
    return Path(root) / 'rights' / domain / installation / environment


def provision_tutor_rights(root, *, environment, installation, expires_at,
                           actors=PARTNER_ACTORS, domains=TUTOR_DOMAINS, renew=False, clock=time.time):
    """Give each receiver key its current rights, until ``expires_at``. A key alone allows nothing.

    Every key is read before anything is written. An existing rights file is
    left alone and reported, so running this again never renews a right that
    has expired or brings back one that was withdrawn. Only ``renew`` does that:
    it writes every right again with the new end.
    """
    require_signed_environment(environment)
    root = require_key_root(root)
    require(type(expires_at) in {int, float} and clock() < expires_at < float('inf'), 'rights_expiry_invalid')
    planned = []
    for domain in sorted(domains):
        profiles = load_receiver_profiles(root, domain=domain, installation=installation,
                                          environment=environment, allowed_actors=frozenset(actors))
        folder = rights_path(root, domain=domain, installation=installation, environment=environment)
        for actor in sorted(actors):
            profile = profiles.lookup(actor + '-' + domain + '-' + environment)
            require(profile is not None, 'key_unavailable')
            planned.append((folder, Caller(
                'agent', profile.actor, profile.principal, installation, environment, domain,
                'signed_request', profile.key_id, profile.capabilities, expires_at, False,
                profile.numeric_user_id)))
    rows = []
    for folder, caller in planned:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        store = RightsStore(folder)
        with _lock_for(folder):
            path = store.path_for(caller.credential_id)
            written = renew or not path.exists()
            if written:
                store.write(caller)
        rows.append({'key_id': caller.credential_id, 'path': str(path), 'written': written})
    return rows


def withdraw_tutor_rights(root, *, environment, installation, actors=PARTNER_ACTORS, domains=TUTOR_DOMAINS):
    """Withdraw rights now. A running tutor refuses from its next check, without a restart.

    Each file is handled on its own. One that is missing or unreadable already
    means no, so it is reported and never stops the others.
    """
    require_signed_environment(environment)
    root = require_key_root(root)
    rows = []
    for domain in sorted(domains):
        folder = rights_path(root, domain=domain, installation=installation, environment=environment)
        store = RightsStore(folder)
        for actor in sorted(actors):
            key_id = actor + '-' + domain + '-' + environment
            if not folder.is_dir():
                rows.append({'key_id': key_id, 'state': 'missing'})
                continue
            with _lock_for(folder):
                try:
                    current = store.load(key_id)
                except DomainError:
                    state = 'unreadable' if store.path_for(key_id).exists() else 'missing'
                else:
                    store.write(replace(current, withdrawn=True))
                    state = 'withdrawn'
            rows.append({'key_id': key_id, 'state': state})
    return rows
