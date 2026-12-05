"""#780: whether the managed helper holds Claude Code, known wherever the platform runs.

The managed helper's lease is a file lock on the Mac, where the connection manager runs, so the portal and Chief of
Staff's scheduler never see it. #778's connection mirror (``guild.supervision_connections``, posted by the Mac's manager)
does reach them: a ``claude-code`` row means the managed helper holds Claude Code. Master Craftsman (the portal) and
Chief of Staff (her scheduler) both ask here, so the partners' saved rows say the same thing (twins).

A row is counted for ``STALE_AFTER`` after it last arrived. The Mac sleeps and travels, and a request sent while it is
away still reaches the managed helper when it returns, so a short bound would let a host task through again. A row older
than that (the manager retired or off for a week) no longer holds host tasks. To clear a retired manager sooner, delete
its row: ``DELETE FROM guild.supervision_connections WHERE agent = 'claude-code'``. Rows are only ever upserted.
"""
from __future__ import annotations

import logging
import os
from datetime import timedelta

STALE_AFTER = timedelta(days=7)
_log = logging.getLogger("supervision.managed")


def _view(environ):
    """The mirror, or None where this process has no database."""
    dsn = environ.get("DATABASE_URL")
    if not dsn:
        return None
    import psycopg2
    from .store import Store
    return Store(lambda: psycopg2.connect(dsn, connect_timeout=5, options="-c statement_timeout=5000")).connection_view()


def from_mirror(environ=None) -> bool:
    """True when the mirror has a recent ``claude-code`` row. No database (a process with no mirror), no row or an old row
    count as not managed. A mirror that can't be read counts as managed (Grok's #780 review): during an outage a host task
    is held, with its line, rather than sent to a helper that may be the managed one. Messages still go."""
    try:
        view = _view(os.environ if environ is None else environ)
        row = ((view or {}).get("agents") or {}).get("claude-code")
        if row is None:
            return False
        received, now = row.get("received_at"), row.get("now")
        if received is not None and now is not None and now - received > STALE_AFTER:
            _log.info("the claude-code connection row is older than %s; not counted as managed (#780)", STALE_AFTER)
            return False
        return True
    except Exception:
        _log.warning("the connection mirror could not be read; host tasks are held until it can (#780)", exc_info=True)
        return True


def managed_claude_code(root, environ=None) -> bool:
    """The managed helper holds Claude Code: its lease seen here (the Mac), or the connection mirror says so."""
    from core.pending_actions.hands import managed_helper
    return managed_helper(root) or from_mirror(environ)


def name_the_helper(items, rows, managed) -> list[dict]:
    """Saved Claude Code rows that name the desktop session (the lease isn't visible here) or no one (Chief of Staff has
    no ledger) name the managed helper instead when ``managed()`` says it holds Claude Code, with the line on what it
    cannot do. ``managed`` is asked only when such a row is there; otherwise the rows are left as they were."""
    from core.pending_actions.hands import DESKTOP, MANAGED, show_held
    unsure = [item for item in items
              if item.get("addressee") == "Claude Code" and item.get("receiver") in (DESKTOP, None)]
    if not unsure or not managed():
        return items
    texts = {row.get("id"): row.get("text") or "" for row in rows}
    for item in unsure:
        item["receiver"] = MANAGED
        held = show_held(texts.get(item.get("id"), ""), MANAGED)
        if held:
            item["held"] = held
    return items
