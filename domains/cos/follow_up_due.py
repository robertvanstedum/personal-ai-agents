"""A dated follow-up comes back on its day (#664).

When Chief of Staff keeps an Actions item with a ``due`` day, the host (never the model) keeps exactly one matching
reminder in her reminder store, which Loop R delivers like any reminder:

- one reminder per item and day, at 09:00 in the owner's time zone on that day, keyed ``cos-due:<item>:<day>:<digest of its words>`` so a
  replayed call is the same reminder;
- moving the day withdraws the old one; clearing the day or closing the item withdraws it;
- a day that is today gets no reminder (it is due now; he sees it on the list);
- an item marked ``guildhall`` (a matter for the owner, Chief of Staff and Master Craftsman together) says so in the
  reminder, so the day prompts him to call the three-way discussion. Nothing is sent to Master Craftsman.

``sync`` never raises: the item is already saved, so a reminder that can't be kept is reported, not hidden.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from domains.cos import reminders

TZ = ZoneInfo("America/Chicago")
AT = time(9, 0)
PREFIX = "cos-due:"
GUILDHALL = " Call the three of you together in the Guildhall to discuss it."


def operation_id(item_id: str, day: str, words: str) -> str:
    """The reminder's key: the item, its day and a short digest of its words, so a renamed item gets a fresh reminder
    (the old one is withdrawn) instead of an idempotency conflict."""
    return f"{PREFIX}{item_id}:{day}:{hashlib.sha256(words.encode()).hexdigest()[:12]}"


def text(row: dict) -> str:
    return f"Due today: {row['title'].rstrip('.')}." + (GUILDHALL if row.get("guildhall") else "")


def sync(row: dict, *, now: datetime | None = None, root=None) -> dict:
    """Bring the item's reminder in line with the item. Returns ``{"state": ...}``:
    ``set`` (with ``on``), ``due_today``, ``withdrawn``, ``none`` or ``not_set`` (with ``why``)."""
    item = row.get("item_id")
    try:
        prefix = f"{PREFIX}{item}:"
        day = row.get("due")
        if row.get("closed_at") is not None or not day:
            return {"state": "withdrawn" if reminders.withdraw(prefix, now=now, root=root) else "none"}
        current = now or datetime.now(timezone.utc)
        when = datetime.combine(date.fromisoformat(day), AT, tzinfo=TZ)
        words = text(row)
        keep = operation_id(item, day, words)
        reminders.withdraw(prefix, keep=keep, now=now, root=root)
        if when.date() <= current.astimezone(TZ).date():
            return {"state": "due_today"}
        reminders.add(when, words, keep, now=current, root=root)
        return {"state": "set", "on": day}
    except reminders.ReminderRefused as refused:
        return {"state": "not_set", "why": refused.code}
    except Exception as error:  # the store is unreadable or the disk refused: say so, never hide it
        return {"state": "not_set", "why": type(error).__name__}
