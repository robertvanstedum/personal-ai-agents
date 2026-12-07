"""The owner's push subscriptions (#787): ``push_subscriptions.json`` in the push folder.

One entry per device, keyed by the SHA-256 of its endpoint:

* a subscription that comes again (same endpoint, or the same device id with a new endpoint) replaces its old entry;
* an entry is deleted on 404 or 410 from the push service, or after ``FAILURES_MAX`` failed sends in a row (a
  refusal of this subscription: a 4xx other than 429; see ``counts_against_device``);
* the file is 0600 and replaced atomically (``files.Folder``).

An endpoint URL is a capability (whoever holds it and the keys can push to the phone): it is never logged and never
returned. ``public()`` gives a device's short id (the first 16 hex digits of the endpoint's hash), so the page can tell
whether its own subscription is known without the server ever showing an endpoint.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import re
from urllib.parse import urlsplit

from .files import FilesUnavailable, Folder
from .settings import DEVICES_MAX, FAILURES_MAX

NAME = "push_subscriptions.json"
SCHEMA = "minimoi.push.subscriptions/1"
ENDPOINT_MAX = 1024
_DEVICE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_B64URL = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
# The push services the portal will POST to. Anything else is refused at subscribe time, so an owner-only form can
# never make the portal send requests to an arbitrary host.
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")


class Refused(ValueError):
    """A subscription that cannot be kept; ``code`` is fixed vocabulary."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def counts_against_device(status) -> bool:
    """Whether a failed send counts toward forgetting the device: the push service refused this subscription (a 4xx
    other than 429). A busy or broken push service (429, 5xx), our own network and our own encryption step (fixed
    codes such as ``http_failed:...`` or ``seal_failed``) say nothing about the device, so they never wipe the owner's
    devices; they show in status as the last error."""
    return isinstance(status, int) and 400 <= status < 500 and status != 429


def endpoint_hash(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode("utf-8")).hexdigest()


def short_id(digest: str) -> str:
    return digest[:16]


def _b64_len(value) -> int | None:
    if not isinstance(value, str) or not _B64URL.match(value) or len(value) > 200:
        return None
    try:
        return len(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
    except (binascii.Error, ValueError):
        return None


def clean(subscription, device=None) -> dict:
    """The fields kept from a browser ``PushSubscription.toJSON()``; anything malformed is refused."""
    if not isinstance(subscription, dict):
        raise Refused("subscription_invalid")
    endpoint = subscription.get("endpoint")
    if not isinstance(endpoint, str) or not 0 < len(endpoint) <= ENDPOINT_MAX:
        raise Refused("endpoint_invalid")
    try:
        parts = urlsplit(endpoint)
    except ValueError:
        raise Refused("endpoint_invalid") from None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
        raise Refused("endpoint_invalid")
    if not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
        raise Refused("endpoint_not_a_push_service")
    keys = subscription.get("keys")
    if not isinstance(keys, dict):
        raise Refused("keys_invalid")
    p256dh, auth = keys.get("p256dh"), keys.get("auth")
    if _b64_len(p256dh) != 65 or _b64_len(auth) != 16:
        raise Refused("keys_invalid")
    if device is not None and (not isinstance(device, str) or not _DEVICE.match(device)):
        raise Refused("device_invalid")
    return {"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}, "device": device}


class SubscriptionStore:
    def __init__(self, folder: Folder):
        self.folder = folder

    # ---- reading ------------------------------------------------------------------------------------------------
    def _load(self) -> dict:
        data = self.folder.read_json(NAME)
        if data is None:
            return {"schema": SCHEMA, "entries": {}}
        if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("entries"), dict):
            raise FilesUnavailable("push_subscriptions_malformed")
        return data

    def entries(self) -> dict:
        """{endpoint hash: entry}. Internal: only the sender sees endpoints."""
        with self.folder.lock():
            return self._load()["entries"]

    def count(self) -> int:
        return len(self.entries())

    def public(self) -> list[dict]:
        """What status may show of each device: no endpoint, no keys."""
        return [{"id": short_id(h), "created_at": e.get("created_at"), "last_ok_at": e.get("last_ok_at"),
                 "failures": e.get("failures", 0)}
                for h, e in sorted(self.entries().items(), key=lambda kv: kv[1].get("created_at") or 0)]

    # ---- writing ------------------------------------------------------------------------------------------------
    def upsert(self, user: str, subscription, now: float, *, device=None) -> tuple[str, bool]:
        """Keep this device's subscription. Returns (short id, new). Its earlier entry (same endpoint, or the same
        device id under another endpoint) is replaced, never added beside it."""
        sub = clean(subscription, device)
        digest = endpoint_hash(sub["endpoint"])
        with self.folder.lock():
            data = self._load()
            entries = data["entries"]
            old = entries.get(digest)
            if sub["device"]:
                for h in [h for h, e in entries.items() if h != digest and e.get("user") == user
                          and e.get("device") == sub["device"]]:
                    del entries[h]
            entries[digest] = {"endpoint": sub["endpoint"], "keys": sub["keys"], "device": sub["device"], "user": user,
                               "created_at": (old or {}).get("created_at") or now, "updated_at": now,
                               "last_ok_at": (old or {}).get("last_ok_at"), "failures": 0, "last_code": None}
            while len(entries) > DEVICES_MAX:          # the oldest goes; a new phone never waits on a stale one
                oldest = min(entries, key=lambda h: entries[h].get("updated_at") or 0)
                del entries[oldest]
            self.folder.write_json(NAME, data)
        return short_id(digest), old is None

    def remove(self, user: str, *, endpoint=None, device=None) -> int:
        """Forget this user's device by endpoint or device id. Returns how many entries went."""
        digest = endpoint_hash(endpoint) if isinstance(endpoint, str) and endpoint else None
        if digest is None and not (isinstance(device, str) and _DEVICE.match(device)):
            raise Refused("unsubscribe_invalid")
        with self.folder.lock():
            data = self._load()
            entries = data["entries"]
            gone = [h for h, e in entries.items() if e.get("user") == user
                    and ((digest is not None and h == digest) or (device is not None and e.get("device") == device))]
            for h in gone:
                del entries[h]
            if gone:
                self.folder.write_json(NAME, data)
        return len(gone)

    def record(self, results: dict, now: float) -> int:
        """Apply one fan-out's results {endpoint hash: status or fixed code}. 2xx resets the failure count; 404 or
        410 deletes the entry at once; anything else counts, and FAILURES_MAX in a row deletes it. Returns how many
        entries were deleted."""
        deleted = 0
        with self.folder.lock():
            data = self._load()
            entries = data["entries"]
            for digest, status in results.items():
                entry = entries.get(digest)
                if entry is None:
                    continue
                if isinstance(status, int) and 200 <= status < 300:
                    entry.update(failures=0, last_ok_at=now, last_code=None)
                elif status in (404, 410):
                    del entries[digest]
                    deleted += 1
                else:
                    entry["last_code"] = status if isinstance(status, int) else str(status)[:40]
                    if not counts_against_device(status):
                        continue
                    entry["failures"] = int(entry.get("failures", 0)) + 1
                    if entry["failures"] >= FAILURES_MAX:
                        del entries[digest]
                        deleted += 1
            self.folder.write_json(NAME, data)
        return deleted
