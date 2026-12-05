"""Phone push (web push to mini-moi installed on the iPhone Home Screen) for Master Craftsman and Chief of Staff (#787).

Design: ``_working/787-design-2026-12-04.md``. Off unless ``MINIMOI_PUSH=on``; off, nothing here runs.

* ``settings``  the environment, parsed once;
* ``vapid``     the private key file (0600 or refused) and its public key;
* ``store``     the owner's devices (``push_subscriptions.json``, 0600, atomic, pruned on 404/410 or 5 failures);
* ``sender``    the Declarative Web Push payload (partner name and "New message", never the text) and the send;
* ``service``   the caps (once per message, one push per partner per 20 s, 200 a day, not while visible) and status.

The portal holds the only copy of the key and of the subscriptions (``minimoi_portal.push``).
"""
from .service import PushService
from .settings import Settings

__all__ = ["PushService", "Settings"]
