"""Phone push in the portal (#787): the routes, Chief of Staff's door and the push thread.

Off unless ``MINIMOI_PUSH=on``. Off, ``install`` returns None and registers nothing (``/sw.js``, the manifest and
``/push/v1/*`` answer as today), and ``start`` starts nothing: everything behaves as before. Telegram is unchanged.

On, the portal holds the only copy of the VAPID key and of the subscriptions. One daemon thread ("minimoi-push")
looks every few seconds for Master Craftsman's new floor rows (``watcher.py``) and sends the joined pushes that are
due. Chief of Staff raises her own messages through ``/internal/push/v1/raise`` (``door.py``).
"""
from __future__ import annotations

import logging
import threading
from urllib.parse import quote

from core.push.settings import TICK_S, Settings

_log = logging.getLogger("minimoi.push")
_SERVICE = None
_WATCHER = None
_THREAD = None
_STOP = threading.Event()
GUILD_FLOOR_PAGE = "/guild-next/guild/build"
COS_PAGE = "/app/cos/"


def navigate_for(base_url: str):
    """The page a tap opens: Master Craftsman's conversation on the Shop floor (``?c=<id>``), the Shop floor itself for
    a row that is no conversation's, or Chief of Staff's Confer with ``?c=<conversation id>``."""
    from minimoi_portal.guild_ui.conversations import ID_RE

    def navigate(partner, conversation_id):
        if partner == "chief_of_staff":
            return f"{base_url}{COS_PAGE}?c={quote(conversation_id, safe='')}"
        if ID_RE.match(conversation_id or ""):
            return f"{base_url}{GUILD_FLOOR_PAGE}?c={quote(conversation_id, safe='')}"
        return f"{base_url}{GUILD_FLOOR_PAGE}"
    return navigate


def install(app, environ, *, base_url, require_owner, current_user, csrf_keys, floor_getter=None):
    """Build the service and register its routes; None when off."""
    global _SERVICE, _WATCHER
    settings = Settings.from_environ(environ, base_url=base_url)
    if not settings.enabled:
        _SERVICE = _WATCHER = None
        return None
    from core.push.service import PushService

    from . import door, routes
    from .watcher import MasterCraftsmanWatcher
    _SERVICE = PushService(settings, navigate=navigate_for(settings.base_url))
    routes.attach(app, _SERVICE, require_owner=require_owner, current_user=current_user, base_url=settings.base_url,
                  csrf_keys=tuple(csrf_keys))
    door_open = door.attach(app, _SERVICE)
    _WATCHER = MasterCraftsmanWatcher(_SERVICE, floor_getter or _guild_floor(app))
    _log.warning("push: on; Chief of Staff door %s", "open" if door_open else "closed")
    return _SERVICE


def _guild_floor(app):
    def floor():
        services = (app.extensions.get("guild_ui_next") or {}).get("services")
        return getattr(services, "floor", None)
    return floor


def current():
    return _SERVICE


def tick():
    """One pass of the push thread: Master Craftsman's new rows, then the joined pushes that are due."""
    if _SERVICE is None:
        return
    try:
        if _WATCHER is not None:
            _WATCHER.poll()
    except Exception as exc:
        _log.warning("push: watcher pass failed (%s)", type(exc).__name__)
    try:
        _SERVICE.flush()
    except Exception as exc:
        _log.warning("push: flush failed (%s)", type(exc).__name__)


def start():
    """Start the one push thread (app.main() only); nothing when push is off."""
    global _THREAD
    if _SERVICE is None or (_THREAD is not None and _THREAD.is_alive()):
        return

    def run():
        while not _STOP.wait(TICK_S):
            tick()
    _THREAD = threading.Thread(target=run, daemon=True, name="minimoi-push")
    _THREAD.start()
