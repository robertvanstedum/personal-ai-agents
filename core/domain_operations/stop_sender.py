"""Pass the owner's Stop on to tutors still working for his turn.

Serves CONTRACT_1_4_1_5_STOP_NOTE_AND_SOURCE_QUESTION v0.1 section 1. The Stop
is already in force at the partner when a note is sent, and never waits for it.
A lost note is accepted: the signed request then ends by itself.
"""
from contextlib import contextmanager
import logging
import threading
import time

from core.domain_api.contract import RequestOrigin

KEEP_S = 900      # the longest a partner's turn lives
_log = logging.getLogger("tutor_stops")


class _Call:
    def __init__(self, client, conversation_id, requesting_turn, at):
        self.client, self.conversation_id, self.requesting_turn = client, conversation_id, requesting_turn
        self.at = at
        self.keep = False      # set by the caller when the tutor may still be working after the call returns


class StopSender:
    """The calls that are out for each live turn, in this process's memory only."""

    def __init__(self, *, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._calls = {}

    @contextmanager
    def out(self, turn, client, conversation_id, requesting_turn):
        """Hold this around the turn's last live check and the call.

        A Stop recorded before that check refuses the call. A Stop recorded
        after it finds the call here, so none falls in between.
        """
        call = _Call(client, conversation_id, requesting_turn, self.clock())
        with self._lock:
            self._forget_old()
            self._calls.setdefault(turn, []).append(call)
        try:
            yield call
        finally:
            if not call.keep:
                with self._lock:
                    calls = self._calls.get(turn, [])
                    if call in calls:
                        calls.remove(call)
                    if not calls:
                        self._calls.pop(turn, None)

    def stop(self, turn):
        """Send one note to each tutor working for ``turn``. Returns at once and never raises."""
        try:
            with self._lock:
                calls = self._calls.pop(turn, [])
            notes = {(call.client.language, call.conversation_id, call.requesting_turn): call for call in calls}
            for call in notes.values():
                threading.Thread(target=self._send, args=(call,), name="tutor-stop", daemon=True).start()
        except Exception as error:
            _log.warning("tutor stop note not sent (%s)", type(error).__name__)

    def _send(self, call):
        try:
            profile = call.client.client.profile
            right = next(right for right in (call.client.language + ".tutor.save", call.client.language + ".tutor.read")
                         if right in profile.capabilities)
            body = dict(conversation_id=call.conversation_id, requesting_turn=call.requesting_turn)
            answer = call.client.client.tell(
                call.client.base + "/stops", body, capability=right,
                origin=RequestOrigin(profile.installation, call.conversation_id, call.requesting_turn))
            if answer.status != 200 or answer.body != {"stopped": True}:
                _log.warning("tutor stop note refused by %s", call.client.language)
        except Exception as error:
            _log.warning("tutor stop note to %s not confirmed (%s)", call.client.language, type(error).__name__)

    def _forget_old(self):
        oldest = self.clock() - KEEP_S
        for turn, calls in list(self._calls.items()):
            calls[:] = [call for call in calls if call.at > oldest]
            if not calls:
                del self._calls[turn]
