"""One background consumer per trusted lead context. Signals contain no authority."""
from threading import Condition
import logging


class WakeDriver:
    def __init__(self, wait, principal, environment, lead, guarded_review, *, recover_result=None, registrations=None):
        self.wait = wait
        self.scope = principal, environment, lead
        self.review = guarded_review
        self.recover_result = recover_result
        self.registrations = registrations
        self.cv = Condition()
        self.pending = True  # recover missed changes on process start
        self.recheck = True
        self.closed = False

    def register(self, req):
        if (req.principal, req.environment, req.lead) != self.scope:
            raise PermissionError('wrong host context')
        state = self.wait.register(req)
        self.source_changed()
        return state

    def source_changed(self):
        # Also called when the source reconnects. Never run inference on the caller.
        self._signal(True)

    def capacity_available(self):
        # Only signal on release of a contended slot, never on each scan.
        self._signal(False)

    def _signal(self, recheck):
        with self.cv:
            self.recheck |= recheck
            self.pending = True
            self.cv.notify()

    def close(self):
        with self.cv:
            self.closed = True
            self.cv.notify_all()

    def run(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.pending or self.closed)
                if self.closed:
                    return
                recheck = self.recheck
                self.pending = self.recheck = False
            try:
                if recheck and self.registrations is not None:
                    self.registrations(self.wait)
                if self.recover_result is not None:
                    for req, state in self.wait.recover(*self.scope, unresolved=True):
                        with self.cv:
                            if self.closed:
                                return
                        if state in ('completion_unknown', 'cancelled_after_claim'):
                            try:
                                self.recover_result(req)
                            except Exception:
                                logging.error('Planning result unavailable')
                for req, state in self.wait.recover(*self.scope):
                    with self.cv:
                        if self.closed:
                            return
                    try:
                        if state == 'waiting' and not (recheck and self.wait.observe(req)):
                            continue
                        # The work gate rechecks Stop, budget, grant and admission.
                        # It owns the durable claim. Never retry unknown outcomes here.
                        self.review(req)
                    except Exception:
                        logging.error('Planning wake deferred for %s', req.identity)
            except Exception:
                logging.error('Planning wake recovery unavailable')
