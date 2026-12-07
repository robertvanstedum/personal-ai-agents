"""The first Chief of Staff reply after a restart or a quiet spell should be as quick as any other (#851).

OpenClaw prepares itself during the first turn it is given, not while it starts, and lets some of that go after half an
hour without one. So the platform gives it that turn in the background, before the owner writes:
  - when the agent announces a new process;
  - when the owner opens the chat, or comes back to it, after a quiet spell. Nothing runs while nobody is there.

The turn has to go to the owner's own agent entry. Each entry has its own database, and OpenClaw checks and tidies that
database when it is first written to: on staging a warm-up of another entry left 12.6 s for the owner's first message. It
is one fixed line in a session of its own, without the platform's context and without a binding, so every tool that goes
through the platform refuses it. It is one short model call. Nothing waits for it, nothing of it reaches a chat, and when
it fails the owner's message is only as slow as before.
"""
import logging
import threading
import time
from collections import deque

log = logging.getLogger("cos.warm_up")

QUIET_S = 25 * 60           # the agent keeps its helpers for 30 minutes (docker/cos-agent-a/keep-helpers-warm.mjs)
START_LIMIT_S = 300         # a new process announces itself before it can answer
CHECK_EVERY_S = 2
PAUSE_AFTER_FAILURE_S = 300
MOST_AN_HOUR = 6            # each is a paid model call: an agent that keeps restarting must not keep spending


def _in_background(work):
    threading.Thread(target=work, name="cos-warm-up", daemon=True).start()


class WarmUp:
    def __init__(self, backend, *, clock=time.monotonic, sleep=time.sleep, background=_in_background):
        self._backend, self._clock, self._sleep, self._background = backend, clock, sleep, background
        self._lock = threading.Lock()
        self._running = False
        self._restarted_at = None       # a restart nobody has warmed yet
        self._failed_at = None
        self._cold = False              # a new process that has had no turn yet
        self._sent = deque(maxlen=MOST_AN_HOUR)

    def restarted(self):
        """The agent announced a new process."""
        if self._able() is None:
            return
        with self._lock:
            self._restarted_at, self._cold = self._clock(), True
            if self._running:
                return                  # the one running takes this restart next
            self._running = True
        self._start()

    def opened(self):
        """The owner opened the chat or came back to it."""
        backend = self._able()
        if backend is None:
            return
        with self._lock:
            now, used = self._clock(), backend.last_used
            if (self._running or not self._cold and used is not None and now - used < QUIET_S
                    or self._failed_at is not None and now - self._failed_at < PAUSE_AFTER_FAILURE_S):
                return
            self._running = True
        self._start()

    def _able(self):
        backend = self._backend()
        return backend if hasattr(backend, "warm_up") else None

    def _start(self):
        try:
            self._background(self._run)
        except Exception:
            with self._lock:
                self._running = False
            log.warning("Chief of Staff's agent was not warmed up: no thread")

    def _run(self):
        while True:
            with self._lock:
                restarted_at, self._restarted_at = self._restarted_at, None
            ok = self._warm(restarted_at)
            with self._lock:
                self._failed_at = None if ok else self._clock()
                if self._restarted_at is None:
                    self._cold = self._cold and not ok
                    self._running = False
                    return

    def _warm(self, restarted_at) -> bool:
        began = self._clock()
        try:
            backend = self._backend()
            while not backend.healthy():
                if restarted_at is None or self._clock() - began > START_LIMIT_S:
                    log.warning("Chief of Staff's agent was not warmed up: it is not answering")
                    return False
                self._sleep(CHECK_EVERY_S)
            used = backend.last_used
            if restarted_at is not None and used is not None and used > restarted_at:
                return True             # the owner's own message came first
            sent = self._clock()
            if len(self._sent) == MOST_AN_HOUR and sent - self._sent[0] < 3600:
                log.warning("Chief of Staff's agent was not warmed up: %d times in the last hour already", MOST_AN_HOUR)
                return False
            self._sent.append(sent)
            backend.warm_up()
            log.info("Chief of Staff's agent warmed up after %s in %.1f s",
                     "a quiet spell" if restarted_at is None else "a restart", self._clock() - sent)
            return True
        except Exception as exc:        # once only: a second try could pay for a second model call
            log.warning("Chief of Staff's agent was not warmed up: %s", type(exc).__name__)
            return False
