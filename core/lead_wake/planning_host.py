"""Compose a lead's existing authorization and spending gates with document waits."""
import logging
import os
from pathlib import Path
import stat
from threading import Lock, Thread

from .planning_wait import PlanningWait
from .wake_driver import WakeDriver


class PlanningHost:
    def __init__(self, runtime, *, directory, client, allowed, gate, source,
                 review, result, publication, ask_number, access=None):
        if runtime.environment != 'dev' or runtime.lead not in ('mc','cos') or gate.actor != runtime.lead:
            raise PermissionError('wrong planning host')
        directory = Path(directory)
        if not directory.is_absolute() or directory.resolve() != directory or not directory.is_dir():
            raise ValueError('dedicated refresh directory required')
        self.path = directory / 'refresh'
        self.last = None
        self.runtime = runtime

        def read(lead, args):
            if lead != runtime.lead:
                raise PermissionError('wrong planning reader')
            return client.planning_initiatives('read', args, scope='personal')

        if access is not None:
            if (access.principal != runtime.principal or access.lead != runtime.lead
                    or gate is not access.gate or publication != access.publication):
                raise PermissionError('review binding mismatch')
            host_allowed = allowed

            def allowed(req):
                try:
                    access.binding(req)
                except PermissionError:
                    return False
                return host_allowed(req)

        self._busy = set()
        self._lock = Lock()
        self.wait = PlanningWait(runtime.inbox, allowed, read, on_busy=self._contended)

        def run(req):
            # The host supplies the work, ask, destination and operation. A pulse
            # carries no document, identity, request or approval.
            if allowed(req) is not True:
                return
            gate.review(self.wait, req, runtime, source, review, ask_no=ask_number(req))
            publish(req)

        def publish(req):
            if allowed(req) is not True:
                return
            state = self.wait.status(req)
            if state == 'cancelled_after_claim':
                # Receipt recovery only. A cancelled turn must never publish.
                self.wait.reconcile(req, runtime.host, result)
            elif state == 'completion_unknown':
                gate.publish(self.wait, req, runtime.host, result, publication)

        self.driver = WakeDriver(self.wait, runtime.principal, runtime.environment,
                                 runtime.lead, run, recover_result=publish,
                                 registrations=access.recover if access is not None else None)
        self.worker = Thread(target=self.driver.run, name=runtime.lead+'-planning', daemon=True)

    def _contended(self, cid):
        with self._lock:
            self._busy.add(cid)

    def _check_capacity(self):
        # Other processes can hold either lane. Probe only after contention,
        # outside the lock. One wake rechecks all ready and unpublished work.
        with self._lock:
            pending, self._busy = self._busy, set()
        if not pending:
            return
        try:
            if any(self.runtime.host.review_available(cid) for cid in pending):
                self.driver.capacity_available()
                return
        except Exception:
            logging.warning('Planning capacity unavailable')
        with self._lock:
            self._busy.update(pending)

    def after_pass(self):
        """Called by the existing helper pass. No new timer or network poll."""
        self._check_capacity()
        try:
            info = self.path.lstat()
            key = (info.st_dev, info.st_ino, info.st_mtime_ns)
            if key == self.last or not stat.S_ISREG(info.st_mode):
                return False
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode) or f.read(9) != b'refresh\n':
                    return False
            self.driver.source_changed()
            self.last = key
            return True
        except FileNotFoundError:
            return False
        except OSError:
            logging.warning('Planning refresh notice unavailable')
            return False
