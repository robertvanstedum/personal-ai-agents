"""The Files panel of Master Craftsman's chat in a real browser (issue 951): the real portal, page and routes; only the
artifact rows are the in-memory stand-in from test_mc_files_panel.py. Desktop and phone widths."""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from playwright.sync_api import expect

from browser_checks_b1 import (browser, server, streaming_mc, fresh_queue, floor,  # noqa: F401
                               _context, _errors, _script, go, FINISH)
from browser_checks_mc_queue import queued  # noqa: F401  (pytest fixture)
from minimoi_portal.guild_ui import mc_tools_wiring
from minimoi_portal.guild_ui.conversations import conversations_of
from test_mc_files_panel import CAPABILITIES, MemoryStore, _record

BUILD = "/guild-next/guild/build"
EXPORT, WORKING = CAPABILITIES


@pytest.fixture
def saved(server, queued, monkeypatch):
    ext = server["app"].extensions["guild_ui_next"]
    # queued has the turn ledger on, which the tools need to count as on; it also puts the settings back afterwards.
    ext["feature_environ"] = {**ext["feature_environ"], "MINIMOI_MC_TOOLS": "1", "MINIMOI_MC_TOOLS_ENV": "dev",
                              "MINIMOI_MC_TOOLS_PRINCIPAL": "robert"}
    monkeypatch.setenv("DATABASE_URL", "not used: the connection is replaced")
    store = MemoryStore()
    monkeypatch.setattr(mc_tools_wiring, "_connect", lambda _dsn: store.connect)
    store.conversations = conversations_of(ext["services"])
    store.runtime = queued["runtime"]
    return store


def _new_chat(server, store):
    conv, _repeated = store.conversations.create("robert", key=str(uuid.uuid4()))
    return conv["id"], f"{server['url']}{BUILD}?c={conv['id']}"


@pytest.mark.parametrize("width", [1440, 390])
def test_the_files_button_opens_the_panel_and_a_file_downloads(browser, server, saved, width, tmp_path):
    ctx, page = _context(browser, server, width, 844)
    errors = _errors(page)
    try:
        cid, url = _new_chat(server, saved)
        go(page, url)
        toggle = page.locator("[data-rail-toggle]")
        expect(toggle).to_be_hidden()                                        # nothing saved: no button
        long_name = "handoff-" + "x" * 50 + ".txt"
        saved.add(_record("robert", cid, [("conversation.txt", "The chat, word for word."), ("conversation.json", "{}")], capability=EXPORT))
        saved.add(_record("robert", cid, [(long_name, "Hand this over.")], minutes=5))
        go(page, url)
        expect(toggle).to_be_visible()
        expect(toggle).to_have_attribute("data-count", "3")
        toggle.focus()
        page.keyboard.press("Enter")                                          # reachable and opened from the keyboard
        close = page.locator("[data-rail-close]")
        expect(close).to_be_focused()
        rows = page.locator("[data-saved-files] > li")
        expect(rows).to_have_count(3)
        expect(rows.nth(1)).to_contain_text("conversation.txt")
        expect(rows.nth(1)).to_contain_text("24 B · 2026-12-13 14:02 UTC")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.evaluate("(() => { const m = document.querySelector('#main'); return m.scrollWidth <= m.clientWidth; })()")
        if width < 641:
            for target in (toggle, close, rows.nth(0).locator("a"), rows.nth(1).locator("a")):
                assert target.bounding_box()["height"] >= 44
        page.screenshot(path=str(tmp_path / f"files-{width}.png"))
        page.keyboard.press("Tab")
        expect(rows.nth(0).locator("a")).to_be_focused()
        with page.expect_download() as got:
            rows.nth(1).locator("a").click()
        assert got.value.suggested_filename == "conversation.txt"
        assert Path(got.value.path()).read_text() == "The chat, word for word."
        close.click()
        expect(page.locator("#main")).to_be_hidden()
        expect(toggle).to_be_focused()
        assert not errors, errors
    finally:
        ctx.close()


@pytest.mark.parametrize("width", [1440, 390])
def test_a_list_that_cannot_be_read_says_so(browser, server, saved, width):
    ctx, page = _context(browser, server, width, 844)
    try:
        cid, url = _new_chat(server, saved)
        saved.down = True
        go(page, url)
        toggle = page.locator("[data-rail-toggle]")
        expect(toggle).to_have_attribute("data-count", "?")
        toggle.click()
        expect(page.locator("[data-saved-files-note]")).to_contain_text("Could not load the list.")
        page.click("[data-rail-close]")
        saved.down = False
        saved.add(_record("robert", cid, [("handoff.txt", "words")]))
        toggle.click()                                                        # opening it looks again
        expect(page.locator("[data-saved-files] > li")).to_have_count(1)
        expect(page.locator("[data-saved-files-note]")).to_be_hidden()
        expect(toggle).to_have_attribute("data-count", "1")
    finally:
        ctx.close()


def test_a_file_saved_in_an_answer_appears_without_a_reload(browser, server, saved):
    saved.runtime.script = _script("Saved. It is under Files.", *FINISH)
    ctx, page = _context(browser, server, 1440, 900)
    try:
        cid, url = _new_chat(server, saved)
        go(page, url)
        expect(page.locator("[data-rail-toggle]")).to_be_hidden()
        saved.add(_record("robert", cid, [("conversation.txt", "words")], capability=EXPORT))
        page.fill("#mc-input", "Please save this chat")
        page.click("[data-mc-send]")
        expect(page.locator("[data-mc-thread]")).to_contain_text("It is under Files.")
        expect(page.locator("[data-rail-toggle]")).to_have_attribute("data-count", "1")
    finally:
        ctx.close()
