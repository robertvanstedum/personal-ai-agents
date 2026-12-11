"""minimoi-planning 913: each tab of the Build Log, clicked in a real browser, shows exactly the rows Master Craftsman's
reading gives for it, in the same order. Run: python -m pytest tests/guild/shop_floor/browser_checks_build_log_views.py
"""
import re
import shutil

import pytest
from playwright.sync_api import expect

from browser_checks_b1 import REPO, _context, _errors, browser, fresh_queue, go, server  # noqa: F401 - fixtures
from core.mc_tools import build_log_read as B
from domains.guild import queue_store as qs
from minimoi_portal.guild_ui.adapters import LiveBuildQueue


def _tool_rows(path, name):
    queue = LiveBuildQueue(qs.QueueStore(path, in_container=False))
    numbers, start = [], 1
    while True:
        data = B.view(queue, view=name, start=start)[1]
        numbers += [i["number"] for i in data["items"]]
        if len(numbers) >= data["total"]:
            return numbers, data["total"]
        start = len(numbers) + 1


@pytest.mark.parametrize("source", ["fixture", "repository copy"])
def test_every_tab_shows_the_rows_the_reading_gives(browser, server, fresh_queue, source):  # noqa: F811
    if source == "repository copy":
        shutil.copy(REPO / "data/guild/build_queue.json", server["queue"])
    ctx, page = _context(browser, server)
    errors = _errors(page)
    go(page, f"{server['url']}/guild-next/guild/build/log")
    for name, key in B.VIEWS.items():
        numbers, total = _tool_rows(server["queue"], name)
        page.click(f'[data-bl-view="{key}"]')
        expect(page.locator(f'[data-bl-view="{key}"] [data-bl-view-n]')).to_have_text(str(total))
        shown = page.locator("[data-bl-body] [data-bl-open]").evaluate_all("els => els.map(e => e.dataset.blOpen)")
        assert [int(n) for n in shown] == numbers, name
    page.click('[data-bl-view="roadmap"]')                     # the tab chosen is remembered, as before
    go(page, f"{server['url']}/guild-next/guild/build/log")
    expect(page.locator('[data-bl-view="roadmap"]')).to_have_attribute("aria-pressed", "true")
    assert not [e for e in errors if not re.search("favicon", e)], errors
    ctx.close()


def test_a_tab_opens_grouped_by_status_and_can_be_listed_by_date(browser, server, fresh_queue):  # noqa: F811
    """The owner's choice, 11 Dec 2026: by status is how a tab opens; the Updated column lists it by date."""
    shutil.copy(REPO / "data/guild/build_queue.json", server["queue"])
    ctx, page = _context(browser, server)
    go(page, f"{server['url']}/guild-next/guild/build/log")
    page.click('[data-bl-view="roadmap"]')
    groups = page.locator("[data-bl-body] tr.bl-group")
    names = [t.split(" · ")[0] for t in groups.all_inner_texts()]
    assert names and len(names) == len(set(names)), names                  # one block for each status
    assert sum(int(t.split(" · ")[1]) for t in groups.all_inner_texts()) == page.locator("[data-bl-row]").count()
    expect(page.locator('th[data-col="status"]')).to_have_attribute("aria-sort", "ascending")
    page.click('[data-bl-sort="updated"]')
    expect(groups).to_have_count(0)
    days = page.locator('[data-bl-body] td[data-col="updated"]').evaluate_all("els => els.map(e => e.title)")
    assert days == sorted(days, reverse=True), "by date, newest first"
    page.click('[data-bl-sort="status"]')
    expect(groups).to_have_count(len(names))
    page.click('[data-bl-view="next"]')                                    # Ranked keeps its own order, no headings
    page.click('[data-bl-sort="rank"]')
    expect(groups).to_have_count(0)
    ctx.close()
