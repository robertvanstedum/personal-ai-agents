"""Separately supervised duty process; no portal startup or default routes.

Spawn isolates each trusted handler so timeout/shutdown can stop a stuck batch.
All factories and handlers must be importable/pickleable with spawn semantics.
"""
from dataclasses import dataclass
import logging
import multiprocessing
import os
import signal
import time
from uuid import uuid4

from .store import LeaseLost, LeaseStore, _name

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Duty:
    name: str
    recover_once: object
    max_items: int = 50
    timeout_s: float = 2.0

    def __post_init__(self):
        _name(self.name)
        if not callable(self.recover_once):
            raise ValueError("recover_once must be callable")
        if type(self.max_items) is not int or not 1 <= self.max_items <= 1000:
            raise ValueError("max_items must be 1..1000")
        if not 0 < self.timeout_s <= 60:
            raise ValueError("timeout_s must be >0 and <=60")


@dataclass(frozen=True)
class FencedDispatchDuty(Duty):
    """Trusted bridge(store, token, limit), owning explicitly fenced transactions.

    Unlike Duty this is NOT a transaction-only callback. The installed bridge
    must fence each transaction and local mutation; only configured local-gate
    stores can run this mode. Never register raw recover_job_start_once here.
    """


def _batch(store, token, duty):
    # Do not inherit a supervisor's SIGTERM handler under other start methods.
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    # Independent Unix watchdog survives SIGKILL of the coordinator parent.
    # Default SIGALRM terminates even a callback that catches Python exceptions.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL, duty.timeout_s)
    try:
        if isinstance(duty, FencedDispatchDuty):
            if store.mutation_gate_dir is None:
                raise ValueError('file-backed duty requires local mutation gate')
            duty.recover_once(store, token, duty.max_items)
        else:
            store.recover_once(token, duty.recover_once, max_items=duty.max_items)
    except BaseException:
        # multiprocessing otherwise prints raw exception messages and traceback.
        # The transaction context already rolled back/closed; expose only failure.
        os._exit(1)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


class Coordinator:
    def __init__(self, connect, *, installation, environment, instance, duties,
                 lease_ms=10000, sql_timeout_ms=1000, poll_s=0.25, mutation_gate_dir=None, restore_epoch=None):
        self.store = LeaseStore(connect, installation=installation, environment=environment,
                                instance=instance, session=str(uuid4()), lease_ms=lease_ms,
                                sql_timeout_ms=sql_timeout_ms, mutation_gate_dir=mutation_gate_dir, restore_epoch=restore_epoch)
        self.duties = tuple(duties)
        if any(isinstance(d, FencedDispatchDuty) for d in self.duties) and mutation_gate_dir is None:
            raise ValueError("file-backed duties require a local mutation gate")
        if len({d.name for d in self.duties}) != len(self.duties):
            raise ValueError("duplicate duty")
        if not 0 < poll_s <= 60:
            raise ValueError("poll_s must be >0 and <=60")
        if any(d.timeout_s * 1000 >= lease_ms for d in self.duties):
            raise ValueError("batch timeout must be shorter than lease")
        self.poll_s = poll_s
        self.tokens = {}
        self.context = multiprocessing.get_context("spawn")

    def tick(self, stop):
        """Run at most one batch per registered duty; return bounded status codes."""
        result = {}
        for duty in self.duties:
            if stop.is_set():
                break
            token = self.tokens.get(duty.name)
            try:
                if token:
                    self.store.renew(token)
                else:
                    token = self.store.acquire(duty.name)
                if token is None:
                    result[duty.name] = "busy"
                    continue
                self.tokens[duty.name] = token
                child = self.context.Process(target=_batch, args=(self.store, token, duty))
                child.start()
                deadline = time.monotonic() + duty.timeout_s
                try:
                    while child.is_alive() and not stop.is_set() and time.monotonic() < deadline:
                        child.join(min(0.05, max(0, deadline - time.monotonic())))
                    result[duty.name] = ("stopped" if stop.is_set() else
                                         "timeout" if child.is_alive() else
                                         "ok" if child.exitcode == 0 else "failed")
                finally:
                    if child.is_alive():
                        child.terminate()
                        child.join(0.5)
                    if child.is_alive():
                        child.kill()
                        child.join(0.5)
                    if child.is_alive():
                        # Do not release authority while containment is unconfirmed.
                        raise RuntimeError("duty child containment failed")
                    child.close()
            except LeaseLost:
                self.tokens.pop(duty.name, None)
                result[duty.name] = "lease_lost"
            except Exception:
                # No callback without a confirmed lease. Never log DSNs/payloads.
                self.tokens.pop(duty.name, None)
                result[duty.name] = "unavailable"
                log.warning("coordinator duty unavailable: %s", duty.name)
        return result

    def shutdown(self):
        for token in list(self.tokens.values()):
            try:
                self.store.release(token)
            except Exception:
                pass  # Failed DB shutdown releases by expiry, never by local clock.
        self.tokens.clear()

    def run(self, stop, *, install_signal_handlers=True):
        """Call in each independent main process with a threading/multiprocessing Event."""
        previous = {}
        if install_signal_handlers:
            for sig in (signal.SIGINT, signal.SIGTERM):
                previous[sig] = signal.signal(sig, lambda *_: stop.set())
        try:
            while not stop.is_set():
                self.tick(stop)
                stop.wait(self.poll_s)
        finally:
            self.shutdown()
            for sig, handler in previous.items():
                signal.signal(sig, handler)
