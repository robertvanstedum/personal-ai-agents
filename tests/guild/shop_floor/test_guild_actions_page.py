"""specs/guild-actions.md, part B: the Guild's Actions page and its tab. The page holds no rows; it loads CoS's own table
script and points it at the routes that already exist."""
from __future__ import annotations

import re

import pytest

from floor_helpers import load_portal, staging  # noqa: F401  (pytest fixtures)

PAGE = "/guild-next/guild/actions"


def _tabs(page):
    start = page.index('<div class="mm-domain-row workshop-row">')
    nav = page[start:page.index("</details>", start)]
    return re.findall(r'<a href="([^"]+)" class="mm-domain-tab subnav-link([^"]*)" data-section="([a-z-]+)"[^>]*>([^<]+)</a>', nav)


def test_off_by_default_no_page_and_no_tab(staging, monkeypatch):
    monkeypatch.delenv("MINIMOI_GUILD_ACTIONS", raising=False)
    assert staging.owner().get(PAGE).status_code == 404
    labels = [t[3] for t in _tabs(staging.owner().get("/guild-next/guild/board").get_data(as_text=True))]
    assert labels == ["Craft", "Board", "Build Log", "Guildhall"]


def test_on_the_tab_sits_after_board_and_is_active_on_its_page(staging, monkeypatch):
    monkeypatch.setenv("MINIMOI_GUILD_ACTIONS", "1")
    r = staging.owner().get(PAGE)
    assert r.status_code == 200
    tabs = _tabs(r.get_data(as_text=True))
    assert [t[3] for t in tabs] == ["Craft", "Board", "Actions", "Build Log", "Guildhall"]
    assert [(t[0], "subnav-active" in t[1]) for t in tabs if t[3] == "Actions"] == [(PAGE, True)]


def test_the_page_is_the_shared_table_pointed_at_the_existing_routes_on_mc_desk(staging, monkeypatch):
    monkeypatch.setenv("MINIMOI_GUILD_ACTIONS", "1")
    page = staging.owner().get(PAGE).get_data(as_text=True)
    assert 'data-fl-api="/app/cos/ui/api/in-flight"' in page and 'data-fl-desk="mc"' in page
    assert 'data-wc-api="/app/cos/work-cards"' in page
    assert 'src="/app/cos/static/cos-in-flight.js' in page and 'src="/app/cos/static/cos-work-cards.js' in page
    assert "Work and records shared with MC." in page
    # The CoS routes check the CoS write token, so the page carries that one, not the Guild's.
    token = re.search(r'<meta name="minimoi-csrf-token" content="([^"]+)">', page).group(1)
    with staging.owner() as c:
        c.get(PAGE)
        with c.session_transaction() as s:
            assert s["cos_web_csrf"] == re.search(r'<meta name="minimoi-csrf-token" content="([^"]+)">',
                                                  c.get(PAGE).get_data(as_text=True)).group(1)
    assert len(token) >= 16


def test_the_token_key_is_the_cos_one(staging):
    from minimoi_portal.guild_ui import actions_page
    assert actions_page.COS_CSRF_KEY == staging.module.COS_CSRF_SESSION_KEY


def test_a_guest_never_reaches_it(staging, monkeypatch):
    monkeypatch.setenv("MINIMOI_GUILD_ACTIONS", "1")
    assert staging.guest().get(PAGE).status_code in (302, 403, 404)
