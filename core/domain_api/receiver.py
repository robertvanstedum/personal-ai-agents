"""Exclusive lock for one running copy of a signed tutor receiver.

Serves specs/door-first-part.md part J. Take the lock first, then wait one
freshness window. Signed calls wait; the tutor's own pages keep working.
A lost or replaced lock file stops signed calls. Callers must not assume a
file lock holds on a second host or on storage that does not keep flock.
"""
from __future__ import annotations

import fcntl
import os
import threading
import time
from pathlib import Path

from core import names
from core.domain_api.admission import caller_from_verified
from core.domain_api.auth import tutor_authenticator
from core.domain_api.contract import DomainError, require, require_signed_environment


# Same window as Authenticator freshness (30s) plus skew. If the allowed age of
# a request changes, this wait is worked out again.
RECEIVER_WAIT_S = 33
TUTOR_DOMAINS = frozenset({'german', 'portuguese'})
PARTNER_ACTORS = frozenset({'cos', 'mc'})


class ReceiverLock:
    """One exclusive flock per tutor, installation and environment.

    Guarantees: at most one holder of this path on this host. Refuses a second
    copy immediately. Recheck held() before a change and before private words.
    """

    def __init__(self, path, *, fd, inode, device, wait_s, monotonic, ready_at):
        self.path = Path(path)
        self.fd = fd
        self.inode = inode
        self.device = device
        self.wait_s = wait_s
        self.monotonic = monotonic
        self.ready_at = ready_at
        self._lock = threading.Lock()

    @classmethod
    def acquire(cls, folder, *, domain, installation, environment, wait_s=RECEIVER_WAIT_S,
                monotonic=None):
        """Lock the file, then start the wait. Does not sleep. Pages may open now."""
        try:
            names.require_domain(domain)
            names.require_installation(installation)
        except names.UnknownName:
            raise DomainError('receiver_scope_invalid') from None
        require(domain in TUTOR_DOMAINS, 'receiver_scope_invalid')
        require_signed_environment(environment, 'receiver_scope_invalid')
        require(type(wait_s) in {int, float} and wait_s >= 0, 'receiver_scope_invalid')
        monotonic = time.monotonic if monotonic is None else monotonic
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        path = folder / (domain + '.' + installation + '.' + environment + '.lock')
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.chmod(path, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise DomainError('receiver_busy', 503) from None
        info = os.fstat(fd)
        return cls(path, fd=fd, inode=info.st_ino, device=info.st_dev, wait_s=wait_s,
                   monotonic=monotonic, ready_at=monotonic() + wait_s)

    def held(self):
        """False when the fd is gone or the path now names a different file."""
        with self._lock:
            try:
                mine = os.fstat(self.fd)
                named = os.stat(self.path)
            except OSError:
                return False
            return (mine.st_ino, mine.st_dev) == (named.st_ino, named.st_dev) == (self.inode, self.device)

    def ready(self):
        return self.held() and self.monotonic() >= self.ready_at

    def require_signed(self):
        """Signed calls only. Pages must not call this."""
        require(self.held(), 'receiver_lock_lost', 503)
        require(self.ready(), 'startup_quarantine', 503)

    def close(self):
        with self._lock:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass


class SignedReceiver:
    """The signed face of one tutor. Pages stay available without it being ready."""

    def __init__(self, lock, authenticator, *, allowed_actors):
        require(isinstance(allowed_actors, (set, frozenset)) and allowed_actors
                and allowed_actors <= PARTNER_ACTORS, 'receiver_scope_invalid')
        self.lock = lock
        self.auth = authenticator
        self.allowed_actors = frozenset(allowed_actors)

    @classmethod
    def open(cls, *, domain, environment, installation, folder, lookup, allowed_actors,
             wait_s=RECEIVER_WAIT_S, clock=None, monotonic=None, **kwargs):
        lock = ReceiverLock.acquire(
            folder, domain=domain, installation=installation, environment=environment,
            wait_s=wait_s, monotonic=monotonic)
        auth = tutor_authenticator(
            lookup, domain=domain, environment=environment, installation=installation,
            clock=clock, monotonic=monotonic, **kwargs)
        return cls(lock, auth, allowed_actors=allowed_actors)

    def pages_open(self):
        """Specialist pages keep working during the wait and without the lock."""
        return True

    def verify(self, *, method, route, raw, headers, capability):
        self.lock.require_signed()
        verified = self.auth.verify(method=method, route=route, raw=raw, headers=headers,
                                    capability=capability)
        require(verified.profile.actor in self.allowed_actors, 'scope_denied', 403)
        return verified

    def revalidate(self, request, *, capability):
        self.lock.require_signed()
        return self.auth.revalidate(request, capability=capability)

    def authorize(self, *, method, route, raw, headers, capability, admission,
                  record_ok=True, live_turn=True):
        """Prove the caller, then decide, under the lock. One credential only."""
        verified = self.verify(method=method, route=route, raw=raw, headers=headers,
                               capability=capability)
        self.revalidate(verified, capability=capability)
        expected = caller_from_verified(verified, kind='agent')
        return admission.check(verified.profile.key_id, capability, expected=expected,
                               record_ok=record_ok, live_turn=live_turn), verified

    def apply(self, verified, admission, capability, change, *, record_ok=True, live_turn=True,
              already_done=None):
        """Change under the lock, or report a save already made if the caller may still read it."""
        self.lock.require_signed()
        self.auth.revalidate(verified, capability=capability)
        expected = caller_from_verified(verified, kind='agent')
        if already_done is not None:
            admission.check(verified.profile.key_id, capability, expected=expected,
                            record_ok=True, live_turn=True)
            return already_done
        require(live_turn, 'record_refused', 403)
        return admission.apply(verified.profile.key_id, capability, change, expected=expected,
                               record_ok=record_ok, live_turn=live_turn)

    def close(self):
        self.lock.close()
