"""Delivering the Action Log's reminders to the owner (specs/action-log.md, reminders).

Runs in the partnership worker, which neither partner's container owns, so a due action comes back to the owner
when Chief of Staff or Master Craftsman is off. Each pass:

1. asks the task service which reminders are waiting (ids and dates only; this seat can read no action);
2. withdraws the notice of any reminder whose action has closed or whose date has moved;
3. for each waiting reminder: tells the service a notice is about to go out for that day, raises one notice at the
   portal's notice door, keyed by the reminder and its day, then tells the service it was sent. Both marks name the
   day, and the service refuses them if the reminder is no longer pending for that day on an open action.

The service's record of the day comes before the notice, so a notice is never out without a record. If the action
closes or moves at any point, or the worker stops, the next pass finds that record and withdraws the notice.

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

    def mark(operation, reminder, day_field):
        """True: recorded. None: refused, because it changed in between (closed, moved, already marked). False: no answer."""
        stamp = "".join(ch for ch in reminder["updated_at"] if ch.isdigit())
        day = reminder["due" if day_field == "due" else "notice"]
        try:
            client.action_log(operation, {"reminder_id": reminder["id"], day_field: day},
                              operation_id=f"{operation}.{reminder['id']}.{day}.{stamp}")
            return True
        except TaskServiceRefused as refused:
            _log.info("action log reminders: %s not recorded (%s)", operation, refused.code)
            return None
        except TaskServiceUnavailable:
            return False
    # Withdraw first: a reminder whose date moved cannot be sent while its old notice is still out.
    for reminder in waiting.get("clear", []):
        if door.resolve(notice_key(reminder["id"], reminder["notice"])) and mark("reminder_cleared", reminder, "notice") is True:
            report["cleared"] += 1
    for reminder in waiting.get("send", []):
        # 1. the service records which day a notice is about to go out for, and refuses if that is no longer the day;
        # 2. the notice; 3. the mark, checked again. A stop anywhere leaves a record the next pass acts on: the
        # reminder is still waiting (sent again, to the same notice) or its notice is on the withdraw list.
        started = mark("reminder_sending", reminder, "due")
        if started is not True:
            report["waiting"] += started is False
            continue
        if not door.raise_notice(notice_key(reminder["id"], reminder["due"]), words(reminder["due"])):
            report["waiting"] += 1
            continue
        outcome = mark("reminder_sent", reminder, "due")
        if outcome is True:
            report["sent"] += 1
        elif outcome is False:
            report["waiting"] += 1
    return report
