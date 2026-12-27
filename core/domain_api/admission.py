"""One description of a caller and one decision. Serves specs/door-first-part.md I-1.

The description never holds a secret. Two credentials are never added together.
A missing or unreadable rights file means no. The final check and the change
share one lock with withdrawal. Reading, saving and review stay separate rights.
The live caller is bound to the verified identity. Turn and record facts are
read inside the lock. Callers must not wait on a model inside change().
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
import threading
from pathlib import Path

from core import names
from core.domain_api.contract import DomainError, IDENTIFIER, require, require_signed_environment

_STORE_LOCKS = {}
_STORE_LOCKS_GUARD = threading.Lock()


def _lock_for(directory):
    key = str(Path(directory).resolve())
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _STORE_LOCKS[key] = lock
        return lock


TUTOR_VERBS = frozenset({'read', 'save', 'review'})
PROVED_BY = frozenset({'signed_request'})


def tutor_right(domain, verb):
    """One tutor right. Reading, saving and review are always three names."""
    try:
        names.require_domain(domain)
    except names.UnknownName:
        raise DomainError('right_invalid') from None
    require(domain in {'german', 'portuguese'} and verb in TUTOR_VERBS, 'right_invalid')
    return domain + '.tutor.' + verb


@dataclass(frozen=True)
class Caller:
    """Who is calling. Information only: it grants nothing until Admission.check."""

    kind: str
    seat: str
    principal: str
    installation: str
    environment: str
    domain: str
    proved_by: str
    credential_id: str
    rights: frozenset[str]
    expires_at: float
    withdrawn: bool = False
    numeric_user_id: int | None = None

    def __post_init__(self):
        try:
            names.require_caller_kind(self.kind)
            names.require_seat(self.seat)
            names.require_principal(self.principal)
            names.require_installation(self.installation)
            names.require_domain(self.domain)
        except names.UnknownName:
            raise DomainError('caller_invalid') from None
        require_signed_environment(self.environment, 'caller_invalid')
        require(self.proved_by in PROVED_BY, 'caller_invalid')
        require(isinstance(self.credential_id, str) and IDENTIFIER.fullmatch(self.credential_id),
                'caller_invalid')
        require(isinstance(self.rights, (set, frozenset)) and all(isinstance(r, str) and IDENTIFIER.fullmatch(r)
                for r in self.rights), 'caller_invalid')
        require(type(self.expires_at) in {int, float} and type(self.withdrawn) is bool, 'caller_invalid')
        require(self.numeric_user_id is None or type(self.numeric_user_id) is int and self.numeric_user_id > 0,
                'caller_invalid')
        object.__setattr__(self, 'rights', frozenset(self.rights))

    def carries_owner_authority(self):
        """True only for the owner's proven person session. An agent seat never does."""
        return self.kind == 'person' and self.seat == 'owner' and self.numeric_user_id is not None

    def wire(self):
        return {
            'kind': self.kind, 'seat': self.seat, 'principal': self.principal,
            'installation': self.installation, 'environment': self.environment,
            'domain': self.domain, 'proved_by': self.proved_by,
            'credential_id': self.credential_id, 'rights': sorted(self.rights),
            'expires_at': self.expires_at, 'withdrawn': self.withdrawn,
            'numeric_user_id': self.numeric_user_id,
        }


def caller_from_verified(request, *, kind):
    """Describe the signed caller. The origin and the secret are not copied."""
    profile = request.profile
    return Caller(kind, profile.actor, profile.principal, profile.installation or '',
                  profile.environment, profile.domain, 'signed_request', profile.key_id,
                  profile.capabilities, request.expires_at, False, profile.numeric_user_id)


class RightsStore:
    """One JSON file per credential. The last good copy is never used as a fallback."""

    def __init__(self, directory):
        self.directory = Path(directory)

    def path_for(self, credential_id):
        require(isinstance(credential_id, str) and IDENTIFIER.fullmatch(credential_id), 'caller_invalid')
        path = (self.directory / (credential_id + '.json')).resolve()
        require(path.parent == self.directory.resolve(), 'rights_unavailable', 403)
        return path

    def load(self, credential_id):
        path = self.path_for(credential_id)
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            raise DomainError('rights_unavailable', 403) from None
        except OSError:
            raise DomainError('rights_unavailable', 403) from None
        try:
            value = json.loads(raw.decode('utf-8'))
            require(type(value) is dict and value.get('credential_id') == credential_id, 'rights_unavailable', 403)
            rights = value.get('rights')
            require(isinstance(rights, list), 'rights_unavailable', 403)
            require(type(value.get('withdrawn')) is bool, 'rights_unavailable', 403)
            require(type(value.get('expires_at')) in {int, float}, 'rights_unavailable', 403)
            return Caller(value['kind'], value['seat'], value['principal'], value['installation'],
                          value['environment'], value['domain'], value['proved_by'], value['credential_id'],
                          frozenset(rights), value['expires_at'], value['withdrawn'],
                          value.get('numeric_user_id'))
        except (DomainError, KeyError, TypeError, ValueError, UnicodeError):
            raise DomainError('rights_unavailable', 403) from None

    def write(self, caller):
        path = self.path_for(caller.credential_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(caller.wire(), sort_keys=True).encode('utf-8')
        tmp = path.with_name(path.name + '.tmp')
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, payload)
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)


class Admission:
    """The final check and the change share this lock with withdrawal.

    Callers must not assume a yes without this check, or combine two credentials.
    """

    def __init__(self, store, *, clock=None):
        import time
        self.store = store
        self.clock = time.time if clock is None else clock
        self._lock = _lock_for(store.directory)

    @staticmethod
    def _fact(value):
        if callable(value):
            value = value()
        require(type(value) is bool, 'record_refused', 403)
        return value

    @staticmethod
    def _same_identity(expected, live):
        return (expected.credential_id, expected.kind, expected.seat, expected.principal,
                expected.installation, expected.environment, expected.domain, expected.proved_by,
                expected.numeric_user_id) == (
                live.credential_id, live.kind, live.seat, live.principal, live.installation,
                live.environment, live.domain, live.proved_by, live.numeric_user_id)

    def decide(self, caller, capability, *, expected=None, record_ok=True, live_turn=True):
        require(isinstance(caller, Caller) and not caller.withdrawn, 'right_withdrawn', 403)
        require(self.clock() <= caller.expires_at, 'right_expired', 403)
        require(capability in caller.rights, 'scope_denied', 403)
        if expected is not None:
            require(isinstance(expected, Caller) and self._same_identity(expected, caller),
                    'scope_denied', 403)
            require(self.clock() <= expected.expires_at, 'right_expired', 403)
            require(capability in expected.rights, 'scope_denied', 403)
        require(self._fact(record_ok) and self._fact(live_turn), 'record_refused', 403)
        return caller

    def check(self, credential_id, capability, *, expected=None, record_ok=True, live_turn=True):
        with self._lock:
            return self.decide(self.store.load(credential_id), capability, expected=expected,
                               record_ok=record_ok, live_turn=live_turn)

    def apply(self, credential_id, capability, change, *, expected=None, record_ok=True, live_turn=True):
        """Run *change* only after the live rights still allow it.

        *change* is the protected write. It must not wait on an external model.
        """
        with self._lock:
            self.check(credential_id, capability, expected=expected, record_ok=record_ok,
                       live_turn=live_turn)
            return change()

    def withdraw(self, credential_id):
        with self._lock:
            try:
                caller = self.store.load(credential_id)
            except DomainError:
                return
            if caller.withdrawn:
                return
            self.store.write(Caller(caller.kind, caller.seat, caller.principal, caller.installation,
                                    caller.environment, caller.domain, caller.proved_by,
                                    caller.credential_id, caller.rights, caller.expires_at, True,
                                    caller.numeric_user_id))
