"""Use the existing staging UAT runner and its private read-only token mount."""
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

origin = "https://dev.minimoi.ai"
with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for width in (1280,375):
        ctx = browser.new_context(viewport={"width":width, "height":812})
        try:
            r = ctx.request.post(origin+"/uat/sign-in", headers={
                "X-MiniMoi-UAT-Token":Path("/run/uat_token").read_text().strip()}, max_redirects=0)
            assert r.status == 200, r.status
            page = ctx.new_page()
            page.set_default_timeout(8000)
            page.goto(origin+"/dashboard",wait_until="domcontentloaded")
            page.locator('a[href="/app/handoffs"]').click()
            page.wait_for_selector('[aria-current="step"]')
            expect(page.locator("article:visible")).to_contain_text("covers catalogue access")
            for i in range(8):
                page.locator("[data-index]").nth(i).click()
                expect(page.locator("article:visible")).to_contain_text("#"+str(i+1))
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            assert page.locator("#next").is_disabled()
            page.reload()
            expect(page.locator("article:visible")).to_contain_text("CoS accepted")
            assert ctx.request.get(origin+"/logout",max_redirects=0).status==302
            print("PASS Dev owner dashboard, all 8 events, reload, layout and logout",width)
        finally:
            ctx.close()
    browser.close()
