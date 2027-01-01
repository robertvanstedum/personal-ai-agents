"""The twin of tests/browser_checks_cos_phone_menu.py on MC's real page: with every row shown, the open ⋯ menu stays inside a
phone's screen and each row can be reached. Offline Chromium; run by name, as the other browser checks."""
import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from browser_checks_cos_phone_menu import MEASURE, ROWS, SETTINGS  # noqa: E402
from test_mc_model_selector import catalogue, floor_db, floored, host, load_portal, routed  # noqa: E402,F401  (fixtures)

MINE = [r for r in ROWS if r.startswith(("[data-partner", ".partner"))]


@pytest.mark.parametrize("width,height", [(320, 700), (375, 812), (390, 844), (639, 800), (1280, 800)])
def test_the_open_mc_menu_stays_inside_the_screen(host, width, height):  # noqa: F811
    def route(r):
        u = urlsplit(r.request.url)
        if u.path.endswith("/mc/partner-settings"):
            return r.fulfill(status=200, body=json.dumps(SETTINGS), headers={"content-type": "application/json"})
        got = host.browser.open(u.path + ("?" + u.query if u.query else ""), method=r.request.method,
                                data=r.request.post_data, content_type=r.request.headers.get("content-type"))
        r.fulfill(status=got.status_code, body=got.data, headers={"content-type": got.content_type})
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        tab = browser.new_context(viewport={"width": width, "height": height}, service_workers="block").new_page()
        tab.route("**/*", route)
        tab.goto("https://founders.invalid/guild-next/guild/build", wait_until="domcontentloaded")
        tab.locator("[data-mc-options] > summary").click()
        tab.locator("[data-mc-options] [data-partner-names-row]").wait_for(state="visible", timeout=8000)
        tab.wait_for_timeout(200)
        boxes = tab.evaluate(MEASURE.replace("data-cos-options", "data-mc-options").replace(".cos-options-body", ".mc-options-body"), MINE)
        browser.close()
    for name, b in boxes.items():
        assert b["left"] >= 0 and b["top"] >= 0 and b["right"] <= width and b["bottom"] <= height, (name, b)
        assert name == "body" or b["on_top"], (name, b)
