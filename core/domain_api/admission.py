"""One description of a caller and one decision. Serves specs/door-first-part.md I-1.

The description never holds a secret. Two credentials are never added together.
A missing or unreadable rights file means no. The final check and the change
share one file lock with withdrawal, including across processes. Reading,
saving, review and word stay separate rights. The signed path must name the
verified caller and the current turn and record facts. A right belongs only
to the credential's own tutor. Owner authority stays false until a person
session is proven.
"""
from __future__ import annotations

from dataclasses import dataclass
import fcntl
import json
import math
import os
import threading
from pathlib import Path

from core import names
from core.domain_api.contract import DomainError, IDENTIFIER, require, require_signed_environment

_STORE_LOCKS = {}
_STORE_LOCKS_GUARD = threading.Lock()


class StoreLock:
    """Exclusive flock plus a thread lock for one rights directory.

    Nested use in one thread keeps the same fd. Another process waits.
    A failed open or flock releases the thread lock and any opened descriptor.
    """

    def __init__(self, directory):
        self.path = Path(directory) / '.rights.lock'
        self._thread = threading.RLock()
        self._local = threading.local()

    def __enter__(self):
        self._thread.acquire()
        fd = None
        try:
            depth = getattr(self._local, 'depth', 0)
            if depth == 0:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
                os.chmod(self.path, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
                self._local.fd = fd
                fd = None
            self._local.depth = depth + 1
            return self
        except BaseException:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self._thread.release()
            raise

    def __exit__(self, *exc):
        try:
            depth = self._local.depth - 1
            self._local.depth = depth
            if depth == 0:
                fd = self._local.fd
                self._local.fd = None
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(fd)
        finally:
            self._thread.release()


def _lock_for(directory):
    key = str(Path(directory).resolve())
    with _STORE_LOCKS_GUARD:
        lock = _STORE_LOCKS.get(key)
        if lock is None:
            lock = StoreLock(Path(directory).resolve())
            _STORE_LOCKS[key] = lock
        return lock


TUTOR_VERBS = frozenset({'read', 'save', 'review', 'word'})
PROVED_BY = frozenset({'signed_request'})


def tutor_right(domain, verb):
    """One tutor right. Reading, saving, review and word are always four names."""
    try:
        names.require_domain(domain)
    except names.UnknownName:
        raise DomainError('right_invalid') from None
    require(domain in {'german', 'portuguese'} and verb in TUTOR_VERBS, 'right_invalid')
    return domain + '.tutor.' + verb


def _finite_expiry(value):
    return type(value) in {int, float} and math.isfinite(value)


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
        prefix = self.domain + '.'
        require(all(r.startswith(prefix) for r in self.rights), 'caller_invalid')
        require(_finite_expiry(self.expires_at) and type(self.withdrawn) is bool, 'caller_invalid')
        require(self.numeric_user_id is None or type(self.numeric_user_id) is int and self.numeric_user_id > 0,
                'caller_invalid')
        object.__setattr__(self, 'rights', frozenset(self.rights))

    def carries_owner_authority(self):
        """False until a person-session adapter proves the owner. A signed key never does."""
        return False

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
    """One JSON file per credential. The last good copy is never used as a fallback.

    write shares the store lock, so a live update cannot race a decision.
    """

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
            require(_finite_expiry(value.get('expires_at')), 'rights_unavailable', 403)
            return Caller(value['kind'], value['seat'], value['principal'], value['installation'],
                          value['environment'], value['domain'], value['proved_by'], value['credential_id'],
                          frozenset(rights), value['expires_at'], value['withdrawn'],
                          value.get('numeric_user_id'))
        except (DomainError, KeyError, TypeError, ValueError, UnicodeError):
            raise DomainError('rights_unavailable', 403) from None

    def write(self, caller):
        with _lock_for(self.directory):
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
    expected, record_ok and live_turn have no defaults on the signed path.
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

    def decide(self, caller, capability, *, expected, record_ok, live_turn):
        require(isinstance(expected, Caller) and self._same_identity(expected, caller),
                'scope_denied', 403)
        require(isinstance(caller, Caller) and not caller.withdrawn, 'right_withdrawn', 403)
        require(self.clock() <= caller.expires_at, 'right_expired', 403)
        require(self.clock() <= expected.expires_at, 'right_expired', 403)
        require(capability.startswith(caller.domain + '.'), 'scope_denied', 403)
        require(capability in caller.rights and capability in expected.rights, 'scope_denied', 403)
        require(self._fact(record_ok) and self._fact(live_turn), 'record_refused', 403)
        return caller

    def check(self, credential_id, capability, *, expected, record_ok, live_turn, gate=None):
        with self._lock:
            if gate is not None:
                gate()
            return self.decide(self.store.load(credential_id), capability, expected=expected,
                               record_ok=record_ok, live_turn=live_turn)

    def apply(self, credential_id, capability, change, *, expected, record_ok, live_turn, gate=None):
        """Run *change* only after the live rights still allow it.

        *change* is the protected write. It must not wait on an external model.
        """
        with self._lock:
            self.check(credential_id, capability, expected=expected, record_ok=record_ok,
                       live_turn=live_turn, gate=gate)
            return change()

    def withdraw(self, credential_id):
        with self._lock:
            caller = self.store.load(credential_id)
            if caller.withdrawn:
                return
            self.store.write(Caller(caller.kind, caller.seat, caller.principal, caller.installation,
                                    caller.environment, caller.domain, caller.proved_by,
                                    caller.credential_id, caller.rights, caller.expires_at, True,
                                    caller.numeric_user_id))
