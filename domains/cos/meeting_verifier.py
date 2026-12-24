"""CoS meeting turns bind the way MC's room bridge does (F2 design v0.2 D5, v0.3 D5/D8; step 4).

The rooms worker sends identifiers only (room, turn id, claim_id). cos-scheduler reads the authoritative Records
snapshot with its own **observe** credential (step 0d: heartbeat only) and requires the turn, room, claim,
addressee, state, owner trigger and members to match before the turn runs:

- ``admit(turn)`` returns the verified facts (members, the owner's trigger text, the claim and the room generation),
  or None. The trigger text comes from the snapshot, never from the worker's POST body.
- ``watch(...)`` re-admits once a second while a turn with tools runs, members included; the first failure revokes the turn's tool binding
  (reason ``admission_lost``), and the watch stops in ``finally``.

The checks are MC's (``minimoi_portal/guild_ui/mc_rooms_bridge.py`` ``admitted``) for addressee ``cos``; which rooms
open what is one shared rule (``core/room_scope``).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from uuid import uuid4

import requests

from core.room_scope import CLOSED, OWNER_PRIVATE, WORKSHOP, meeting_scope, still_within

_log = logging.getLogger("cos.meeting_verifier")
ADMIT_DEADLINE_S = 5.0


class RecordsMeetingVerifier:
    def __init__(self, base_url: str, token, *, principal: str = "robert", member: str | None = None, session=None,
                 clock=time.monotonic):
        """``principal``: the owner as this installation names them (it goes into the turn's binding, as for a chat).
        ``member``: the owner's member id in Records, which is what a meeting's messages and member list carry.
        They were one value until the installation's principal became the portal's signed id; a meeting was then
        refused because Records still says the member id. Unset, the member id is the principal, as before."""
        self.base = base_url.rstrip("/")
        self._token = token
        self.principal = principal
        self.member = member or principal
        self.session = session or requests.Session()
        if hasattr(self.session, "trust_env"):
            self.session.trust_env = False
        self._clock = clock

    def _bearer(self) -> str:
        return self._token() if callable(self._token) else self._token

    def _heartbeat(self, turn_id: str, claim_id: str, snapshot: bool):
        started = self._clock()
        response = self.session.request(
            "POST", f"{self.base}/api/v1/turns/{turn_id}/heartbeat",
            data=json.dumps({"claim_id": claim_id, "intent": "dispatch", "snapshot": snapshot}),
            headers={"Authorization": "Bearer " + self._bearer(), "Idempotency-Key": str(uuid4()),
                     "Content-Type": "application/json", "Accept": "application/json"},
            timeout=(3, ADMIT_DEADLINE_S), allow_redirects=False)
        if response.status_code != 200 or self._clock() - started >= ADMIT_DEADLINE_S:
            return None
        body = response.json()
        return body if isinstance(body, dict) and body.get("dispatch") is True else None

    def posted(self, turn_id: str, claim_id: str) -> bool | None:
        """Does this claim's reply stand in the meeting? None when Records did not say. A heartbeat without an intent admits nothing,
        and for a posted turn it changes nothing."""
        try:
            response = self.session.request(
                "POST", f"{self.base}/api/v1/turns/{turn_id}/heartbeat", data=json.dumps({"claim_id": claim_id}),
                headers={"Authorization": "Bearer " + self._bearer(), "Idempotency-Key": str(uuid4()),
                         "Content-Type": "application/json", "Accept": "application/json"},
                timeout=(3, 3), allow_redirects=False)
            if response.status_code != 200:
                return None if response.status_code >= 500 else False
            return response.json().get("state") == "committed"
        except (AttributeError, ValueError, requests.RequestException):
            return None

    def admit(self, turn: dict) -> dict | None:
        """The verified facts for this meeting turn, or None (never raises on a refusal)."""
        try:
            turn_id, room, claim_id = turn["id"], turn["room"], turn.get("claim_id")
            if not isinstance(claim_id, str) or not claim_id:
                return None
            body = self._heartbeat(turn_id, claim_id, snapshot=True)
        except (KeyError, TypeError, ValueError, requests.RequestException):
            return None
        if body is None:
            return None
        snap = body.get("turn") or {}
        trigger = snap.get("trigger") or {}
        people = snap.get("room_members") or []
        if (snap.get("id") != turn_id or snap.get("room") != room or snap.get("claim_id") != claim_id
                or snap.get("addressee") != "cos" or snap.get("state") != "running" or snap.get("discussion_reply")
                or trigger.get("actor") != self.member or trigger.get("kind") != "message"
                or trigger.get("origin") is not None or not isinstance(trigger.get("text"), str)
                or not trigger["text"].strip() or not isinstance(snap.get("generation"), str) or not snap["generation"]):
            return None
        scope = meeting_scope(people, self.member)
        return {"members": people, "scope": scope, "owner_private": scope == OWNER_PRIVATE,
                # Review S5: the quoted meeting context comes from the snapshot too, never the worker's body.
                "context": {"room": room, "brief": snap.get("brief"), "transcript": snap.get("transcript"),
                            "coverage": snap.get("coverage")},
                "trigger_text": trigger["text"], "claim_id": claim_id, "room_generation": snap["generation"],
                # Lane G: an owner approval turn names the registry row of a card CoS published in this room.
                "room_approval": snap.get("room_approval"),
                "trigger_seq": snap.get("trigger_seq"),
                # owner_words: the verified trigger text, kept with the binding so an owner-private meeting turn can
                # cite Robert's words (Lane G: initiatives filed from Guildhall).
                "binding": {"origin": "meeting", "principal": self.principal, "audience": room, "claim_id": claim_id,
                            "owner_words": trigger["text"],
                            "room_generation": snap["generation"], "trigger_seq": snap.get("trigger_seq"),
                            # With another agent's words in the prompt, the tool listener refuses every change.
                            **({"read_only": True} if scope == WORKSHOP else {})}}

    def document(self, turn_id: str, claim_id: str, doc_id: str) -> tuple[str, bytes, str] | None:
        """(name, bytes, sha256) of one file shared in this turn's room, or None. Records decides which rooms, and serves
        it only for this installation's live claim; the hash is checked here again (Lane G, #681 D)."""
        import base64
        import hashlib
        try:
            r = self.session.request(
                "POST", f"{self.base}/api/v1/turns/{turn_id}/documents/{doc_id}",
                data=json.dumps({"claim_id": claim_id}),
                headers={"Authorization": "Bearer " + self._bearer(), "Idempotency-Key": str(uuid4()),
                         "Content-Type": "application/json", "Accept": "application/json"},
                timeout=(3, 30), allow_redirects=False)
            if r.status_code != 200:
                return None
            body = r.json()
            data = base64.b64decode(body["base64"])
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return None
        sha = hashlib.sha256(data).hexdigest()
        return (body.get("name") or "file", data, sha) if sha == body.get("sha256") else None

    def still_admitted(self, turn_id: str, claim_id: str, generation: str, scope: str = OWNER_PRIVATE) -> bool:
        """The turn is still running, in a room that still fits the ``scope`` it was admitted under. An invitation does
        not change the generation, so the members are read each time, as MC's bridge does."""
        try:
            body = self._heartbeat(turn_id, claim_id, snapshot=True)
        except (TypeError, ValueError, requests.RequestException):
            return False
        turn = body.get("turn") if body is not None else None
        return (isinstance(turn, dict) and body.get("generation") == generation
                and scope != CLOSED and still_within(scope, turn.get("room_members"), self.member))

    def watch(self, turn_id: str, claim_id: str, generation: str, on_lost, scope: str = OWNER_PRIVATE, *,
              interval_s: float = 1.0):
        """Start the once-a-second re-admission. Returns a ``stop()`` callable for the turn's ``finally``."""
        halt = threading.Event()

        def loop():
            while not halt.wait(interval_s):
                if not self.still_admitted(turn_id, claim_id, generation, scope):
                    # Review S8: record the real reason, and never lose a failed revoke silently.
                    for attempt in (1, 2):
                        try:
                            on_lost(turn_id, "admission_lost")
                            _log.info("cos meeting turn %s lost admission; tools revoked", turn_id[:8])
                            return
                        except Exception:
                            _log.exception("cos meeting turn %s: revoke after lost admission failed (attempt %d)",
                                           turn_id[:8], attempt)
                    return
        thread = threading.Thread(target=loop, name=f"cos-meeting-watch-{turn_id[:8]}", daemon=True)
        thread.start()

        def stop():
            halt.set()
            thread.join(timeout=interval_s + ADMIT_DEADLINE_S)
        return stop
