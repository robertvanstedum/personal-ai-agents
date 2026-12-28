"""Whether this host uses the Action Log (specs/action-log.md): one answer for the owner's pages and both partners.

It lives in ``core`` because every image that asks has ``core``; not every one has the task service's client."""
from __future__ import annotations

FLAG = "MINIMOI_ACTION_LOG"


def action_log_on(environ) -> bool:
    return (environ.get(FLAG) or "").strip().lower() in ("1", "on", "true", "yes")
