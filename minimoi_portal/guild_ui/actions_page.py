"""The Guild's Actions page: the owner's and Master Craftsman's side of the one Actions table (specs/guild-actions.md).

    GET /guild/actions      the page; 404 unless MINIMOI_GUILD_ACTIONS is on

The table itself is in the CoS store and has one writer, in cos-scheduler. This module holds no rows and has no API of
its own. The page loads the same script as CoS's Actions page and that script calls the routes that already exist, in the
owner's signed-in browser:

- rows: ``/app/cos/ui/api/in-flight`` (the portal checks the owner and the CoS write token, signs the write, and the CoS
  app saves it; minimoi_portal/app.py cos_proxy, domains/cos/in_flight.py);
- work cards waiting for the owner: ``/app/cos/work-cards`` (served by the portal itself).

So this page needs the CoS write token, not the Guild's: those routes check the session token kept under
``COS_CSRF_KEY``. It is rendered as the same meta tag CoS's own page carries.

Off (the default), the route answers 404 and the tab is not drawn: nothing else changes.
"""
from __future__ import annotations

import os

from flask import abort, render_template

from .. import csrf
from . import owner_page

FLAG = "MINIMOI_GUILD_ACTIONS"
COS_CSRF_KEY = "cos_web_csrf"          # minimoi_portal.app.COS_CSRF_SESSION_KEY; a test holds the two equal
COS_PREFIX = "/app/cos"


def enabled(environ=None) -> bool:
    return ((os.environ if environ is None else environ).get(FLAG) or "").strip().lower() in ("1", "on", "true", "yes")


def nav_state() -> dict:
    """What every Guild page needs to draw the Actions tab: only whether it shows."""
    return {"on": enabled()}


@owner_page
def page():
    """The owner only, like every Guild page: the portal's own guard, before anything is rendered."""
    if not enabled():
        abort(404)
    from .pages import _context
    return render_template("guild_floor/actions.html", cos_prefix=COS_PREFIX, cos_csrf=csrf.token(COS_CSRF_KEY),
                           **_context("actions", "Actions", "Actions", page_open=True))
