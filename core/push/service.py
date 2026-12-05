"""Phone push for Master Craftsman and Chief of Staff (#787): caps, the visible report, the fan-out, status.

The owner's decision (4 Dec): every new message from either partner notifies the phone, for visibility; it will be
scaled back later. Telegram is unchanged; push is added beside it.

Caps (design, 4 Dec):

* each message is pushed at most once, keyed by partner and message id;
* each partner gets at most one push per ``JOIN_S`` seconds; a message sooner than that joins the next push, which is
  sent by ``flush`` (the push thread) once the window has passed and opens the newest joined message's conversation;
* at most ``DAILY_CEILING`` pushes a day (the owner's local day);
* no push for a conversation the owner reported visible within the last ``VISIBLE_S`` seconds.

The caps' memory (which messages were handled, the day's count, each partner's last push) is kept in
``push_state.json`` beside the subscriptions, so a restart neither repeats a push nor resets the day's count. The
visible reports are kept in memory only: they are worth 45 seconds.

Every outcome is a fixed code. Nothing here logs an endpoint, a key or message text; the payload never carries text.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import sender as snd
from .files import FilesUnavailable, Folder
from .settings import DAILY_CEILING, JOIN_S, VISIBLE_S
from .store import SubscriptionStore
from .vapid import KeyRefused, load_key

_log = logging.getLogger("minimoi.push")
STATE = "push_state.json"
STATE_SCHEMA = "minimoi.push.state/1"
HANDLED_MAX = 2000
_ID = re.compile(r"^[A-Za-z0-9._:/-]{1,128}$")
_DAY_ZONE = ZoneInfo("America/Chicago")


def local_day(now: float) -> str:
    return datetime.fromtimestamp(now, _DAY_ZONE).date().isoformat()


def iso(moment: float | None) -> str | None:
    return None if moment is None else datetime.fromtimestamp(moment, timezone.utc).isoformat(timespec="seconds")


class PushService:
    def __init__(self, settings, *, folder: Folder | None = None, clock=time.time, seal=None, post=None, key_loader=None,
                 navigate=None):
        self.settings = settings
        self.folder = folder or Folder(settings.root)
        self.store = SubscriptionStore(self.folder)
        self.clock = clock
        self._seal = seal or snd.seal
        self._post = post or snd.post
        self._key_loader = key_loader or load_key
        self._navigate = navigate or (lambda partner, conversation_id: settings.base_url + "/")
        self._lock = threading.RLock()          # caps decisions
        self._send_lock = threading.Lock()      # one fan-out at a time
        self._seen = {}                         # (partner, conversation id) → when the owner last reported it visible
        self._inflight = set()                  # partners with a push being sent now: a message meanwhile joins the next
        self.last_error = None
        self.last_sent_at = None

    # ---- the visible report -------------------------------------------------------------------------------------
    def seen(self, partner: str, conversation_id: str, *, visible: bool = True) -> None:
        self._check(partner, conversation_id)
        with self._lock:
            if visible:
                self._seen[(partner, conversation_id)] = self.clock()
            else:
                self._seen.pop((partner, conversation_id), None)
            if len(self._seen) > 200:
                cutoff = self.clock() - VISIBLE_S
                self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}

    def _visible(self, partner, conversation_id, now) -> bool:
        at = self._seen.get((partner, conversation_id))
        return at is not None and now - at <= VISIBLE_S

    # ---- the caps' memory ---------------------------------------------------------------------------------------
    def _state(self) -> dict:
        """The caps' memory. A malformed file is rebuilt empty (a push may then repeat once), never a stop."""
        try:
            data = self.folder.read_json(STATE)
        except FilesUnavailable as exc:
            if str(exc) != "push_file_malformed":
                raise
            data = None
        if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
            data = {"schema": STATE_SCHEMA}
        data.setdefault("handled", {})          # "partner:message id" → when
        data.setdefault("last_push", {})        # partner → when its last push went
        data.setdefault("pending", {})          # partner → {"conversation_id", "keys": [...], "since"}
        data.setdefault("day", None)
        data.setdefault("day_count", 0)
        data.setdefault("last_sent_at", None)
        data.setdefault("last_error", None)
        return data

    def _save(self, data):
        handled = data["handled"]
        if len(handled) > HANDLED_MAX:
            keep = sorted(handled.items(), key=lambda kv: kv[1])[-HANDLED_MAX:]
            data["handled"] = dict(keep)
        self.folder.write_json(STATE, data)

    @staticmethod
    def _check(partner, conversation_id, message_id="x"):
        if partner not in snd.PARTNERS:
            raise ValueError("partner_invalid")
        for value in (conversation_id, message_id):
            if not isinstance(value, str) or not _ID.match(value):
                raise ValueError("id_invalid")

    # ---- a new message ------------------------------------------------------------------------------------------
    def raise_message(self, partner: str, conversation_id: str, message_id: str) -> str:
        """A new message from a partner. Returns "sent", "joined", "duplicate", "visible", "ceiling", "no_devices",
        "unavailable", "key_unavailable:<code>" or "failed". Never raises for a send problem; a malformed call raises
        ValueError."""
        self._check(partner, conversation_id, message_id)
        key = f"{partner}:{message_id}"
        with self._lock:
            now = self.clock()
            try:
                with self.folder.lock():
                    data = self._state()
                    pending = data["pending"].get(partner)
                    if key in data["handled"] or (pending and key in pending.get("keys", [])):
                        return "duplicate"
                    if self._visible(partner, conversation_id, now):
                        data["handled"][key] = now
                        self._save(data)
                        return "visible"
                    last = data["last_push"].get(partner)
                    if pending or partner in self._inflight or (last is not None and now - last < JOIN_S):
                        joined = pending or {"keys": [], "since": now}
                        joined["keys"] = (joined.get("keys", []) + [key])[-50:]
                        joined["conversation_id"] = conversation_id
                        data["pending"][partner] = joined
                        self._save(data)
                        return "joined"
                    # Claimed under the same lock as the checks: a second call for this message is a duplicate, and a
                    # message for this partner while this push is being sent joins the next one (Chief of Staff's door
                    # is threaded, so two raises can arrive together).
                    data["handled"][key] = now
                    self._save(data)
                    self._inflight.add(partner)
            except FilesUnavailable as exc:
                self._error(str(exc))
                return "unavailable"
        try:
            return self._send(partner, conversation_id, [key])
        finally:
            with self._lock:
                self._inflight.discard(partner)

    def flush(self) -> dict:
        """Send each partner's joined push whose window has passed (the push thread calls this every tick)."""
        out = {}
        for partner in list(snd.PARTNERS):
            with self._lock:
                now = self.clock()
                try:
                    with self.folder.lock():
                        data = self._state()
                        pending = data["pending"].get(partner)
                        last = data["last_push"].get(partner)
                        if not pending or partner in self._inflight or (last is not None and now - last < JOIN_S):
                            continue
                        del data["pending"][partner]
                        cid, keys = pending.get("conversation_id"), list(pending.get("keys", []))
                        if self._visible(partner, cid, now):
                            for k in keys:
                                data["handled"][k] = now
                            self._save(data)
                            out[partner] = "visible"
                            continue
                        self._save(data)
                        self._inflight.add(partner)
                except FilesUnavailable as exc:
                    self._error(str(exc))
                    out[partner] = "unavailable"
                    continue
            try:
                out[partner] = self._send(partner, cid, keys)
            finally:
                with self._lock:
                    self._inflight.discard(partner)
        return out

    # ---- the fan-out ---------------------------------------------------------------------------------------------
    def _reserve(self, partner, keys, now) -> str | None:
        """Count this push against the day and mark its messages handled. None when it may go, else why not."""
        with self.folder.lock():
            data = self._state()
            day = local_day(now)
            if data["day"] != day:
                data["day"], data["day_count"] = day, 0
            for k in keys:
                data["handled"][k] = now
            if data["day_count"] >= DAILY_CEILING:
                self._save(data)
                return "ceiling"
            data["day_count"] += 1
            if partner in snd.PARTNERS:
                data["last_push"][partner] = now
            self._save(data)
        return None

    def _send(self, partner, conversation_id, keys, *, title=None, body=snd.BODY, navigate=None) -> str:
        now = self.clock()
        try:
            key = self._key_loader(self.settings)
        except KeyRefused as exc:
            self._error(f"key_unavailable:{exc.code}")
            return f"key_unavailable:{exc.code}"
        try:
            entries = self.store.entries()
        except FilesUnavailable as exc:
            self._error(str(exc))
            return "unavailable"
        if not entries:
            with self._lock:
                try:
                    with self.folder.lock():
                        data = self._state()
                        for k in keys:
                            data["handled"][k] = now
                        self._save(data)
                except FilesUnavailable:
                    pass
            return "no_devices"
        with self._lock:
            try:
                why = self._reserve(partner, keys, now)
            except FilesUnavailable as exc:
                self._error(str(exc))
                return "unavailable"
        if why:
            self._error(why)
            return why
        message = snd.payload(title or snd.PARTNERS[partner], navigate or self._navigate(partner, conversation_id),
                              body=body)
        data = snd.encode(message)
        results = {}
        with self._send_lock:
            for digest, entry in entries.items():
                results[digest] = snd.send_one(entry, data, key=key, contact=self.settings.contact,
                                               topic=snd.TOPICS[partner], seal_fn=self._seal, post_fn=self._post,
                                               now=now)
        try:
            pruned = self.store.record(results, self.clock())
        except FilesUnavailable:
            pruned = 0
        ok = [s for s in results.values() if isinstance(s, int) and 200 <= s < 300]
        bad = [s for s in results.values() if not (isinstance(s, int) and 200 <= s < 300)]
        if ok:
            self.last_sent_at = now
        if bad:
            self._error(str(bad[-1]))
        self._remember(now if ok else None)
        _log.info("push: %s to %d device(s), %d ok, %d failed, %d forgotten", partner, len(results), len(ok), len(bad),
                  pruned)
        return "sent" if ok else "failed"

    def _error(self, code: str):
        self.last_error = code
        _log.warning("push: %s", code)
        self._remember(None)

    def _remember(self, sent_at):
        try:
            with self._lock, self.folder.lock():
                data = self._state()
                if sent_at is not None:
                    data["last_sent_at"] = sent_at
                data["last_error"] = self.last_error
                self._save(data)
        except FilesUnavailable:
            pass

    # ---- the owner's own actions ---------------------------------------------------------------------------------
    def test(self) -> str:
        """One test notification to every device of the owner. Bypasses dedupe, the 20 s join and the visible report
        (the owner asked for it); counts against the daily ceiling."""
        return self._send("test", "test", [], title=snd.TEST_TITLE, body=snd.TEST_BODY,
                          navigate=self.settings.base_url + "/guild-next/guild/build")

    def public_key(self) -> str | None:
        return self.settings.public_key

    def status(self) -> dict:
        """Counts, times and fixed codes only; never an endpoint or a key."""
        try:
            devices = self.store.public()
            with self._lock, self.folder.lock():
                data = self._state()
        except FilesUnavailable as exc:
            return {"enabled": True, "state": str(exc), "devices": None, "device_ids": [], "last_sent_at": None,
                    "last_error": self.last_error, "sent_today": None, "daily_ceiling": DAILY_CEILING}
        try:
            self._key_loader(self.settings)
            key_state = "ok"
        except KeyRefused as exc:
            key_state = exc.code
        today = local_day(self.clock())
        return {"enabled": True, "state": "ok", "key": key_state, "devices": len(devices),
                "device_ids": [d["id"] for d in devices],
                "last_sent_at": iso(data.get("last_sent_at")), "last_error": data.get("last_error"),
                "sent_today": data["day_count"] if data["day"] == today else 0, "daily_ceiling": DAILY_CEILING}
