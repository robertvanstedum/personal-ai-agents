"""Exercise the local synthetic desk. Requires Playwright and Chromium."""
from playwright.sync_api import sync_playwright, expect

url="http://127.0.0.1:4344/"
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel="chrome")
    for width in [1280,390]:
        page=browser.new_page(viewport={"width":width,"height":860})
        page.set_default_timeout(4000)
        page.goto(url)
        status=page.locator("#status")
        def advance(phase):
            page.locator("#go").click()
            expect(status).to_have_text(phase)
            assert page.evaluate("document.body.scrollWidth<=window.innerWidth")
        advance("requested")
        advance("assigned")
        advance("offered")
        page.locator("#entry").fill("Yes K-wrong")
        page.locator("#go").click()
        expect(page.locator("#error")).to_contain_text("refused")
        page.locator("#entry").fill(page.locator("#code").inner_text())
        advance("queued")
        advance("claimed")
        case=page.url
        page.reload()
        expect(status).to_have_text("claimed")
        if width==390:
            page.on("dialog", lambda d:d.accept())
            page.locator("#stop").click()
            expect(status).to_have_text("held")
        else:
            advance("returned")
            advance("verified")
            advance("accepted")
            expect(page.locator("#events li")).to_have_count(8)
            page.locator("#fresh").click()
            expect(status).to_have_text("new")
            page.goto(case)
            page.reload()
            expect(status).to_have_text("accepted")
        assert page.request.post(url+"case",data={}).status==403
        print("PASS browser",width,status.inner_text())
        page.close()
    browser.close()
