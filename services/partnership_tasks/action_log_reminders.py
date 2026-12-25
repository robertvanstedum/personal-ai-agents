"""Delivering the Action Log's reminders to the owner (specs/action-log.md, reminders).

Runs in the partnership worker, which neither partner's container owns, so a due action comes back to the owner
when Chief of Staff or Master Craftsman is off. Each pass:

1. asks the task service which reminders are waiting (ids and dates only; this seat can read no action);
2. for each, raises one notice at the portal's notice door, keyed by the reminder and its day, then tells the
   service it was sent. The service checks again at that moment that the reminder is still pending and its action
   still open;
3. withdraws the notice of any reminder whose action has closed or whose date has moved.

A notice never carries a title. It says that an action is due and where to look; the owner reads it on his Actions
page, signed in.

No duplicate: the door answers the same key and words with the notice that is already open, so a pass that stopped
between the notice and the mark raises nothing new on the next pass. (One case remains: the owner dismisses the
notice in exactly that gap. He then sees it once more.)

Never raises: a door or service that cannot be reached leaves the reminder pending for the next pass.
"""
from __future__ import annotations

import json
import logging

import requests

from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable

_log = logging.getLogger("partnership.action_log_reminders")
RAISE, RESOLVE = "/internal/notices/v1/raise", "/internal/notices/v1/resolve"


def notice_key(reminder_id: str, day: str) -> str:
    return f"action-due:{reminder_id}:{day}"


def words(day: str) -> str:
    """Fixed words for one reminder and day: the door needs the same words for the same key."""
    return f"An action on your list is due {day}. Open Actions in the Guild to see it."


class NoticeDoor:
    """The portal's notice door, for the two calls delivery needs. True when the door accepted, False otherwise."""

    def __init__(self, base_url: str, token, *, session=None, timeout=(3, 10)):
        self.base, self._token, self.timeout = base_url.rstrip("/"), token, timeout
        self.session = session or requests.Session()
        if hasattr(self.session, "trust_env"):
            self.session.trust_env = False

    def _post(self, path: str, body: dict) -> bool:
        token = self._token() if callable(self._token) else self._token
        try:
            r = self.session.post(self.base + path, data=json.dumps(body), timeout=self.timeout, allow_redirects=False,
                                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        except requests.RequestException:
            return False
        return r.status_code == 200

    def raise_notice(self, key: str, text: str) -> bool:
        return self._post(RAISE, {"key": key, "words": text})

    def resolve(self, key: str) -> bool:
        return self._post(RESOLVE, {"key": key})


def one_pass(client, door) -> dict:
    """``client`` is the worker's own TaskClient (a platform seat with ``deliver``); ``door`` a NoticeDoor."""
    report = {"sent": 0, "cleared": 0, "waiting": 0, "off": False}
    try:
        waiting = client.action_log("reminders_waiting", {})
    except TaskServiceRefused:                       # the Action Log is off here, or this seat has no ``deliver``
        report["off"] = True
        return report
    except TaskServiceUnavailable:
        return report

    def mark(operation, reminder, name):
        stamp = "".join(ch for ch in reminder["updated_at"] if ch.isdigit())
        try:
            client.action_log(operation, {"reminder_id": reminder["id"]},
                              operation_id=f"{name}.{reminder['id']}.{stamp}")
            return True
        except TaskServiceRefused as refused:        # it changed in between (closed, moved, already marked): not ours now
            _log.info("action log reminders: %s not recorded (%s)", name, refused.code)
            return None
        except TaskServiceUnavailable:
            return False
    for reminder in waiting.get("send", []):
        key = notice_key(reminder["id"], reminder["due"])
        if not door.raise_notice(key, words(reminder["due"])):
            report["waiting"] += 1
            continue
        outcome = mark("reminder_sent", reminder, "sent")
        if outcome is True:
            report["sent"] += 1
        elif outcome is None:                        # the action closed or moved while the notice went out: take it back
            door.resolve(key)
        else:
            report["waiting"] += 1
    for reminder in waiting.get("clear", []):
        if door.resolve(notice_key(reminder["id"], reminder["notice"])) and mark("reminder_cleared", reminder, "cleared") is True:
            report["cleared"] += 1
    return report
