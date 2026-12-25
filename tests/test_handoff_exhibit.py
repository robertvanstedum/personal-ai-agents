import os
import pytest

@pytest.fixture
def exhibit(monkeypatch, tmp_path):
    from minimoi_portal import app as portal, auth
    from werkzeug.security import generate_password_hash
    import json
    monkeypatch.setattr(auth, "AUTH_DIR", tmp_path)
    account = dict(username="trial",tier="owner",password_hash=generate_password_hash("local-test-password"))
    (tmp_path/"users.json").write_text(json.dumps({"users":[account]}))
    for k,v in dict(MINIMOI_ENV="staging",MINIMOI_ROLE="standby",BASE_URL="https://dev.minimoi.ai",
                    MINIMOI_REVIEW_EXAMPLE="1").items():
        monkeypatch.setenv(k,v)
    # The staging TLS terminator retains the original Host header.
    original = portal.app.wsgi_app
    def through_proxy(env, start):
        env["HTTP_HOST"] = env.get("HTTP_X_TEST_HOST", "dev.minimoi.ai")
        return original(env, start)
    monkeypatch.setattr(portal.app,"wsgi_app", through_proxy)
    return portal.app.test_client(),auth


def test_access(exhibit, monkeypatch):
    c,auth=exhibit
    path="/app/handoffs"
    assert c.get(path).status_code == 302
    for tier in ["guest","family","admin","owner"]:
        with c.session_transaction() as session:
            session["user"]=dict(username="trial",tier=tier)
        r=c.get(path)
        if tier!="owner":
            assert r.status_code in (302,403,404) and b"catalogue" not in r.data
    assert r.status_code==200 and "no-store" in r.headers["Cache-Control"]
    assert b"Which catalogue records" in r.data and r.data.count(b"No reason recorded")==6
    assert r.data.count(b"Audit reference")==8 and b"K-" not in r.data
    assert c.post(path,json={}).status_code==405
    assert c.get(path,headers={"X-Test-Host":"wrong.example"}).status_code==404
    dashboard = c.get("/dashboard")
    assert dashboard.status_code == 200 and b"/app/handoffs" not in dashboard.data
    monkeypatch.setattr(auth,"load_users",lambda: [])
    assert c.get(path).status_code==404
    assert b"/app/handoffs" not in c.get("/dashboard").data


@pytest.mark.parametrize("key,value", [("MINIMOI_ENV","production"),("MINIMOI_ROLE","production"),
                                      ("BASE_URL","https://minimoi.ai"),("MINIMOI_REVIEW_EXAMPLE","0")])
def test_disabled(exhibit,monkeypatch,key,value):
    c,_=exhibit
    with c.session_transaction() as sess:
        sess["user"]=dict(username="trial",tier="owner")
    monkeypatch.setenv(key,value)
    assert c.get("/app/handoffs").status_code==404
    assert b"/app/handoffs" not in c.get("/dashboard").data


@pytest.mark.skipif(not os.getenv("EXHIBIT_CHROME"), reason="opt-in Chromium")
def test_browser(exhibit):
    from werkzeug.serving import make_server
    from threading import Thread
    from playwright.sync_api import sync_playwright,expect
    c,_=exhibit
    server=make_server("127.0.0.1",0,c.application,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.environ["EXHIBIT_CHROME"])
            for width in (390,1280):
                page=browser.new_page(viewport={"width":width,"height":850})
                page.goto(f"http://127.0.0.1:{server.server_port}/login")
                page.fill("#username","trial")
                page.fill("#password","local-test-password")
                page.locator("button[type=submit]").click()
                expect(page.locator('a[href="/app/handoffs"]')).to_have_count(0)
                page.goto(f"http://127.0.0.1:{server.server_port}/app/handoffs")
                expect(page.locator("article:visible")).to_contain_text("covers catalogue access")
                page.locator("#next").focus()
                page.keyboard.press("Enter")
                expect(page.locator("article:visible")).to_contain_text("Offer approved")
                for i in range(8):
                    page.locator("[data-index]").nth(i).click()
                    expect(page.locator("article:visible")).to_contain_text("#"+str(i+1))
                    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
                page.reload()
                expect(page.locator("article:visible")).to_contain_text("CoS accepted")
                assert page.locator("#next").is_disabled()
                page.close()
            browser.close()
    finally:
        server.shutdown()
        thread.join()

def test_bad_snapshot(exhibit,monkeypatch,tmp_path):
    from minimoi_portal import handoff_exhibit
    c,_=exhibit
    with c.session_transaction() as sess:
        sess["user"]=dict(username="trial",tier="owner")
    bad=tmp_path/"receipt.json"
    monkeypatch.setattr(handoff_exhibit,"RECEIPT",bad)
    assert c.get("/app/handoffs").status_code==503
    bad.write_text("{}")
    assert c.get("/app/handoffs").status_code==503
    assert c.get("/dashboard").status_code==200
