"""Local browser acceptance for the Action Log in Chief of Staff's Actions tab (specs/action-log.md): the framed page and
the script around it, over the real store. Not part of the default run; needs Chrome."""
from pathlib import Path

from playwright.sync_api import expect

from browser_checks_b1 import _context, _errors, browser, fresh_queue, server  # noqa: F401  (fixtures)
from services.partnership_tasks import action_log as AL
from test_action_log_page import OwnerClient
from tests.partnership.synth import service as task_service

SCRIPT = (Path(__file__).resolve().parents[3] / "domains/cos/static/cos-action-log.js").read_text()


def test_the_tab_loads_lists_adds_closes_and_refreshes_after_a_reply(browser, server, monkeypatch, tmp_path):  # noqa: F811
    from minimoi_portal.guild_ui import tasks_owner_api
    svc = task_service(tmp_path / "tasks")
    (tmp_path / "al").mkdir()
    log = AL.ActionLog(tmp_path / "al", environment="synthetic", installation="home", clock=svc._clock)
    monkeypatch.setenv("MINIMOI_ACTION_LOG", "1")
    monkeypatch.setattr(tasks_owner_api, "_client", lambda user=None: OwnerClient(log))
    log.write("cos", "open", {"title": "From CoS"}, "cos-open-001")
    log.write("mc", "open", {"title": "From MC"}, "mc-open-0001")
    for width, height in ((1280, 900), (390, 844)):
        ctx, page = _context(browser, server, width, height)
        errors = _errors(page)
        page.evaluate("""() => { document.body.innerHTML = '<section id="tab-flight"><iframe id="cos-actions" '
            + 'style="width:100%;height:700px;border:0" data-actions-src="/guild-next/cos-actions"></iframe></section>'; }""")
        page.add_script_tag(content=SCRIPT, type="module")
        assert page.locator("#cos-actions").get_attribute("src") is None                  # nothing loads until the tab opens
        page.evaluate("document.getElementById('tab-flight').classList.add('active')")
        frame = page.frame_locator("#cos-actions")
        expect(frame.locator("[data-al-open]")).to_have_count(1)
        expect(frame.locator(".al-title")).to_have_text("From CoS")
        expect(page.locator("body")).to_have_class("show-cos-flight")
        frame.locator("[data-al-agent]").select_option("")
        expect(frame.locator("[data-al-open]")).to_have_count(2)
        frame.locator("[data-al-agent]").select_option("cos")
        frame.locator("input[name=title]").fill("Added here")
        frame.locator("[data-al-new] button[type=submit]").click()
        expect(frame.locator("[data-al-open]")).to_have_count(2)
        expect(frame.locator("[data-toast]")).to_have_text("Saved.")
        frame.locator("[data-al-open]", has_text="Added here").click()
        frame.locator("text=Close as done").click()
        expect(frame.locator("[data-al-open]")).to_have_count(1)
        log.write("cos", "open", {"title": f"Saved in the chat {width}"}, f"cos-open-{width}")
        page.evaluate("document.dispatchEvent(new CustomEvent('cos:chat-rendered'))")
        expect(frame.locator(".al-title", has_text=f"Saved in the chat {width}")).to_have_count(1)
        row = log.read("cos", "list", {"query": str(width)})["items"][0]
        log.write("cos", "close", {"id": row["id"], "revision": 1}, f"cos-close-{width}")
        assert page.evaluate("document.getElementById('cos-actions').contentDocument.documentElement.scrollWidth "
                             "<= document.getElementById('cos-actions').clientWidth")
        assert not errors, errors
        ctx.close()
