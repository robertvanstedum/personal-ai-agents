"""Synthetic real-app acceptance under a disposable native PostgreSQL cluster."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import importlib
import json
import secrets
import sqlite3
from threading import Thread
from uuid import uuid4

import psycopg2
from psycopg2 import sql
import pytest
import requests
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

from core import native_review_wire as wire, portal_assertion
from native_coordination import grant_route, install


@contextmanager
def server(app):
    instance = make_server("127.0.0.1", 0, app, threaded=True)
    worker = Thread(target=instance.serve_forever, daemon=True)
    worker.start()
    try:
        yield "http://127.0.0.1:" + str(instance.server_port)
    finally:
        instance.shutdown()
        worker.join()


@pytest.fixture(scope="module")
def real_development(tmp_path_factory):
    import os
    from domains.cos.history import History
    from minimoi_portal import auth
    from minimoi_portal.guild_ui.conversations import ConversationStore

    pg = os.environ.get("NATIVE_REVIEW_TEST_DSN")
    if not pg:
        pytest.skip("Set NATIVE_REVIEW_TEST_DSN to a disposable empty PostgreSQL database")
    root = tmp_path_factory.mktemp("real_native_review")
    history_dir = root / "cos"
    history_dir.mkdir()
    records = History(history_dir, "dev")
    origin = records.create("Synthetic catalogue review")["conversation_id"]
    other = records.create("Unrelated fixture")["conversation_id"]
    private = records.create("Private fixture", private=True)["conversation_id"]
    queue = root / "build_queue.json"
    queue.write_text('{"items": []}')
    mc_store = ConversationStore(root, base_floor="shop")
    mc = mc_store.create("fixture-owner", key="synthetic-first-review")[0]["id"]
    mc_other = mc_store.create("fixture-owner", key="synthetic-unrelated")[0]["id"]
    auth_dir = root / "auth"
    auth_dir.mkdir()
    password = secrets.token_urlsafe(24)
    db_logins = {
        "lead": "fixture_lead", "coordinator": "fixture_coordinator", "approver": "fixture_approver",
        "reviewer": "fixture_reviewer", "verifier": "fixture_verifier",
    }
    users = {role: "fixture-" + role for role in db_logins}
    users["approver"] = "fixture-owner"
    tiers = {role: ("owner" if role == "approver" else "family") for role in users}
    auth_users = [
        {"username": user, "tier": tiers[role], "password_hash": generate_password_hash(password)}
        for role, user in users.items()
    ]
    auth_users.append({"username": "fixture-unrelated", "tier": "family",
                       "password_hash": generate_password_hash(password)})
    (auth_dir / "users.json").write_text(json.dumps({"users": auth_users}))
    route = uuid4()
    with psycopg2.connect(pg) as db, db.cursor() as cur:
        for login in db_logins.values():
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (login,))
            if cur.fetchone() is None:
                cur.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(login)))
    install(pg)
    grant_route(pg, route, "review-dev-fixture", "synthetic", *(db_logins[role] for role in
                ("approver", "lead", "coordinator", "reviewer", "verifier")),
                datetime.now(timezone.utc) + timedelta(hours=1))
    key_path = root / "portal-signing-key"
    key_path.write_text("fixture:" + secrets.token_hex(32))
    config_path = root / "review-config.json"
    config = {"route": str(route), "mc_owner": users["approver"], "mc_thread": mc, "ttl": 300,
              "delay": 0, "session_seconds": 600, "seats": {}}
    env = {
        "MINIMOI_ENV": "dev", wire.FLAG: "1", wire.KEY_ENV: str(key_path), wire.OWNER_ENV: users["approver"],
        wire.THREAD_ENV: origin, "MINIMOI_NATIVE_REVIEW_COS_NONCE_FILE": str(root / "cos-nonce.sqlite3"),
        "MINIMOI_NATIVE_REVIEW_HOST_DB": str(root / "host.sqlite3"),
        "MINIMOI_NATIVE_REVIEW_CONFIG": str(config_path), "COS_CONVERSATIONS_DIR": str(history_dir),
        "COS_STORE_ENVIRONMENT": "dev", "COS_OWNER_ASSERTION_KEY_FILE": str(key_path),
        "COS_OWNER_ASSERTION_ENV": "dev", "COS_OWNER_ASSERTION_NONCE_FILE": str(root / "cos-owner-nonce.sqlite3"),
        "PORTAL_COS_OWNER_KEY_FILE": str(key_path), "PORTAL_COS_OWNER_ENV": "dev",
        "DATABASE_URL": pg, "GUILD_QUEUE_PATH": str(queue), "MINIMOI_GUILD_NEXT": "1",
        "PORTAL_SECRET_KEY": secrets.token_hex(32), "BASE_URL": "http://127.0.0.1",
        "MINIMOI_COS_WRITE_GUARD": "1", "DISABLE_TELEGRAM_POLL": "1",
    }
    for role, login in db_logins.items():
        dsn_env = ("NATIVE_FIXTURE_" + role).upper()
        env[dsn_env] = psycopg2.extensions.make_dsn(pg, user=login)
        config["seats"][role] = {"username": users[role], "tier": tiers[role],
                                 "label": "Synthetic " + role, "dsn_env": dsn_env}
    config_path.write_text(json.dumps(config))
    with pytest.MonkeyPatch.context() as patch:
        for name, value in env.items():
            patch.setenv(name, value)
        patch.setattr(auth, "AUTH_DIR", auth_dir)
        from apscheduler.schedulers.background import BackgroundScheduler
        patch.setattr(BackgroundScheduler, "start", lambda self, *a, **kw: None)
        cos = importlib.import_module("domains.cos.chief_of_staff")
        with server(cos.app) as cos_url:
            patch.setenv("COS_BACKEND", cos_url)
            portal = importlib.import_module("minimoi_portal.app")
            assert portal.GUILD_MOUNTS["guild_next"] == "on"
            assert portal.app.extensions["native_review"]
            with server(portal.app) as portal_url:
                yield locals()


def test_portal_roles_and_original_return(real_development, monkeypatch):
    fx = real_development
    portal, cos = fx["portal"], fx["cos"]
    native = portal.app.extensions["native_review"]
    cos_route = "/app/cos/native-reviews/" + fx["origin"]
    mc_route = "/guild-next/native-reviews/" + fx["mc"]
    desk = "/app/native-reviews"
    owners = {
        "lead": cos_route, "approver": cos_route, "coordinator": mc_route,
        "reviewer": desk, "verifier": desk,
    }
    clients, tokens = {}, {}
    import re
    for role, path in owners.items():
        client = portal.app.test_client()
        assert client.post("/login", data={"username": fx["users"][role], "password": fx["password"]}).status_code == 302
        response = client.get(path)
        assert response.status_code == 200, response.get_data(as_text=True)
        token = re.search(r'data-csrf="([^"]+)"', response.get_data(as_text=True)).group(1)
        clients[role], tokens[role] = client, token

    def view(role):
        response = clients[role].get(owners[role], headers={"Accept": "application/json"})
        assert response.status_code == 200, response.json
        return response.json["cases"]

    def post(role, action, revision, cid=None, *, status=200, command=None, origin=None, **body):
        payload = dict(action=action, revision=revision, command=command or str(uuid4()), **body)
        if cid:
            payload["case"] = cid
        response = clients[role].post(owners[role], json=payload, headers={
            "X-CSRF-Token": tokens[role], "X-Record-Mode": "on_record",
            **({"Origin": origin} if origin else {}),
        })
        assert response.status_code == status, response.json
        return response.json

    assert portal.app.test_client().get(cos_route).status_code == 404
    unrelated = portal.app.test_client()
    unrelated.post("/login", data={"username": "fixture-unrelated", "password": fx["password"]})
    assert unrelated.get(desk).status_code == 404
    assert clients["approver"].get("/app/cos/native-reviews/" + fx["other"]).status_code == 404
    assert clients["approver"].get("/app/cos/native-reviews/" + fx["private"]).status_code == 404
    assert clients["coordinator"].get("/guild-next/native-reviews/" + fx["mc_other"]).status_code == 404
    assert clients["coordinator"].get(cos_route).status_code == 404
    assert clients["lead"].post(cos_route, json={"action": "request"}).status_code == 403
    post("lead", "request", 0, brief="Synthetic catalogue access review", origin="https://other.invalid", status=403)
    post("lead", "request", 0, brief="Synthetic catalogue access review", model="forged", status=422)
    request_command = str(uuid4())
    first = post("lead", "request", 0, command=request_command, brief="Synthetic catalogue access review")
    case = first["id"]
    duplicate = post("lead", "request", 0, command=request_command, brief="Synthetic catalogue access review")
    assert duplicate["id"] == case and duplicate["replay"]
    assert view("lead")[0]["request_command"] == request_command
    post("coordinator", "assign", 1, case)
    post("coordinator", "offer", 2, case, reason="Synthetic reviewer knows catalogue permissions")
    first_code = view("approver")[0]["approval"]
    assert first_code.startswith("K-")
    for role in ("lead", "coordinator", "reviewer", "verifier"):
        assert first_code not in json.dumps(view(role))
    assert view("approver")[0]["brief"] == "Synthetic catalogue access review"
    post("coordinator", "offer", 3, case, reason="Renewed offer for exact catalogue question")
    current = view("approver")[0]
    assert current["approval"] != first_code
    post("approver", "approve", 3, case, confirmation="Yes " + first_code, status=409)
    post("lead", "approve", 4, case, confirmation="Yes " + current["approval"], status=404)
    post("approver", "approve", 4, case, confirmation="Yes " + current["approval"])
    assert view("reviewer")[0]["phase"] == "queued"
    post("reviewer", "claim", 5, case)
    assert view("reviewer")[0]["brief"] == "Synthetic catalogue access review"
    answer = "Read public catalogue metadata only.\nPreserve UTF-8 evidence: café."
    post("reviewer", "return", 6, case, answer=answer)
    received = view("verifier")[0]
    assert received["answer"] == answer
    assert "answer" not in view("coordinator")[0] and "answer" not in view("lead")[0]
    post("verifier", "verify", 7, case, digest="f" * 64, status=409)
    verify_command = str(uuid4())
    post("verifier", "verify", 7, case, command=verify_command, digest=received["digest"])
    assert post("verifier", "verify", 7, case, command=verify_command, digest=received["digest"])["replay"]
    assert view("lead")[0]["answer"] == answer
    assert "answer" not in view("coordinator")[0]
    assert clients["lead"].get(cos_route).status_code == 200

    actual_post = requests.post
    lost = False
    def post_then_drop(url, *args, **kwargs):
        nonlocal lost
        response = actual_post(url, *args, **kwargs)
        if url.endswith(wire.RETURN_PATH) and not lost:
            lost = True
            assert response.status_code == 200
            raise requests.ConnectionError("synthetic lost success")
        return response

    accept_command = str(uuid4())
    with monkeypatch.context() as patch:
        patch.setattr("minimoi_portal.native_review.requests.post", post_then_drop)
        accepted = post("lead", "accept", 8, case, command=accept_command, reason="Addresses permissions")
    assert accepted["phase"] == "accepted" and accepted["delivery"] == "pending"
    assert view("lead")[0]["delivery"] == "pending"
    assert post("lead", "repair", 9, case)["delivery"] == "kept"
    assert post("lead", "accept", 8, case, command=accept_command, reason="Addresses permissions")["replay"]
    notes = cos._history.turns(fx["origin"])["notes"]
    assert len(notes) == 1 and notes[0]["text"] == "Verified review from Synthetic reviewer.\n\n" + answer
    assert not cos._history.turns(fx["other"])["notes"]
    assert "answer" not in view("coordinator")[0]
    assert len(view("lead")[0]["evidence"]) == 9
    assert "fixture_coordinator" not in json.dumps(view("lead"))
    native.store.revoke_case(case)
    assert view("lead") == []
    post("lead", "repair", 9, case, status=404)

    reviewer_cookie = clients["reviewer"].get_cookie("session")
    clients["reviewer"].get("/logout")
    clients["reviewer"].set_cookie("session", reviewer_cookie.value)
    assert clients["reviewer"].get(desk).status_code == 404
    with sqlite3.connect(native.store.path) as db:
        db.execute("UPDATE session SET expires = 0")
    assert clients["approver"].get(cos_route).status_code == 404


def test_bridge_signature_and_disabled(real_development):
    fx = real_development
    from minimoi_portal.native_review import install as install_portal
    from domains.cos.native_review import install as install_cos
    from flask import Flask

    off = Flask("disabled test")
    install_portal(off, {}, current_user=lambda: None, auth=None, cos_origin="",
                   base_url="", cos_csrf_key="", mc_prefix="/guild-next", mc_mount="guild_ui_next")
    assert not install_cos(off, {}, lambda: None)
    assert off.test_client().get("/app/native-reviews").status_code == 404
    assert off.test_client().post(wire.ACCESS_PATH).status_code == 404
    client = fx["cos"].app.test_client()
    raw = json.dumps({"conversation": fx["origin"]}).encode()
    assert client.post(wire.ACCESS_PATH, json={"conversation": fx["origin"]},
                       headers={"X-Minimoi-User-Id": fx["users"]["approver"]}).status_code == 404
    key = portal_assertion.load_key(fx["key_path"])
    header = portal_assertion.sign(key, audience=wire.AUDIENCE, env="dev",
                                   subject="owner:" + fx["users"]["approver"],
                                   method="POST", target=wire.ACCESS_PATH, body=raw)
    headers = {wire.HEADER: header, "Content-Type": "application/json"}
    assert client.post(wire.ACCESS_PATH, data=raw, headers=headers).status_code == 200
    assert client.post(wire.ACCESS_PATH, data=raw, headers=headers).status_code == 404


def test_five_seat_browser_and_refresh_recovery(real_development):
    import os
    import re
    from playwright.sync_api import expect, sync_playwright

    if os.environ.get("NATIVE_REVIEW_BROWSER") != "1":
        pytest.skip("Set NATIVE_REVIEW_BROWSER=1 with Playwright Chromium installed")
    fx = real_development
    base = fx["portal_url"]
    cos_route = "/app/cos/native-reviews/" + fx["origin"]
    mc_route = "/guild-next/native-reviews/" + fx["mc"]
    fixture_workspace = "/app/native-reviews"
    paths = dict(lead=cos_route, approver=cos_route, coordinator=mc_route,
                 reviewer=fixture_workspace, verifier=fixture_workspace)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("NATIVE_REVIEW_CHROMIUM"))
        contexts = {}
        pages = {}
        for seat, path in paths.items():
            context = browser.new_context()
            page = context.new_page()
            page.goto(base + "/login?next=" + path)
            page.locator("#username").fill(fx["users"][seat])
            page.locator("#password").fill(fx["password"])
            page.locator("button[type=submit]").click()
            page.wait_for_url(base + path)
            expect(page.get_by_role("heading", name="Text reviews")).to_be_visible()
            contexts[seat], pages[seat] = context, page

        lead, mc, owner, reviewer, verifier = (pages[role] for role in
                                                 ("lead", "coordinator", "approver", "reviewer", "verifier"))
        lead.get_by_label("Review brief").fill("Browser fixture: catalogue access")
        lost = False

        def lose_first_success(route):
            nonlocal lost
            if route.request.method == "POST" and not lost:
                response = route.fetch()
                assert response.ok
                lost = True
                route.abort("failed")
            else:
                route.continue_()

        lead.route("**/app/cos/native-reviews/*", lose_first_success)
        lead.get_by_role("button", name="Request review").click()
        expect(lead.get_by_role("status")).to_have_text(re.compile("result is uncertain"))
        lead.reload()
        expect(lead.get_by_text("Browser fixture: catalogue access")).to_be_visible()
        assert lead.evaluate("Object.keys(sessionStorage).every(key => !key.endsWith(':request'))")

        mc.reload()
        mc.get_by_role("button", name="Take responsibility").click()
        mc.get_by_label("Why this reviewer").fill("Browser fixture reviewer covers source permissions")
        mc.get_by_role("button", name="Record offer").click()
        expect(mc.get_by_role("heading", name="Offered")).to_be_visible()
        owner.reload()
        code = owner.locator("strong").inner_text()
        assert re.fullmatch(r"Yes K-[A-F0-9]{12}", code)
        for page in (lead, mc, reviewer, verifier):
            page.reload()
            assert code not in page.locator("main").inner_text()
        owner.get_by_label("Confirmation").fill(code)
        owner.get_by_role("button", name="Approve this offer").click()
        expect(owner.get_by_role("heading", name="Queued")).to_be_visible()

        reviewer.reload()
        reviewer.get_by_role("button", name="Claim review").click()
        answer = "Browser fixture result: keep private attachments separate."
        reviewer.get_by_label("Review answer").fill(answer)
        reviewer.get_by_role("button", name="Return review").click()
        expect(reviewer.get_by_text("No reviews here yet.")).to_be_visible()
        verifier.reload()
        expect(verifier.get_by_text(answer, exact=True)).to_be_visible()
        verifier.get_by_role("button", name="Verify this answer").click()
        expect(verifier.get_by_text("No reviews here yet.")).to_be_visible()

        lead.reload()
        expect(lead.get_by_text(answer, exact=True)).to_be_visible()
        lead.get_by_label("Acceptance reason").fill("Browser fixture addresses review scope")
        lead.get_by_role("button", name="Accept verified review").click()
        expect(lead.get_by_text("Kept in Confer")).to_be_visible()

        owner.goto(base + "/app/cos/?c=" + fx["origin"])
        expect(owner.locator("#chat-log").get_by_text(answer, exact=False)).to_be_visible()
        owner.locator(".conv-more summary").click()
        expect(owner.get_by_role("link", name="Text reviews")).to_have_attribute("href", cos_route)
        owner.goto(base + "/app/cos/?c=" + fx["other"])
        expect(owner.locator("[data-native-review-thread]")).to_be_hidden()
        expect(owner.locator("#chat-log").get_by_text(answer, exact=False)).to_have_count(0)
        mc.reload()
        assert answer not in mc.locator("main").inner_text()
        browser.close()


@pytest.mark.parametrize("outage", ["path", "guard", "both"])
def test_logout_under_write_lock(real_development, outage):
    from contextlib import ExitStack, closing
    fx = real_development
    app = fx["portal"].app
    store = app.extensions["native_review"].store
    browser = app.test_client()
    credentials = {"username": fx["users"]["lead"], "password": fx["password"]}
    assert browser.post("/login", data=credentials).status_code == 302
    path = "/app/cos/native-reviews/" + fx["origin"]
    assert browser.get(path).status_code == 200
    cookie = browser.get_cookie("session")
    with browser.session_transaction() as current:
        nonce = current["native_review_session"]
    with ExitStack() as stack:
        for key in (("path", "guard") if outage == "both" else (outage,)):
            db = stack.enter_context(closing(sqlite3.connect(getattr(store, key))))
            db.execute("BEGIN IMMEDIATE")
        result = browser.get("/logout")
        assert result.status_code == (503 if outage == "both" else 302)
        assert browser.get_cookie("session") is None
        if outage != "both":
            previous = app.test_client()
            previous.set_cookie("session", cookie.value)
            assert previous.get(path).status_code == 404
    browser.set_cookie("session", cookie.value)
    if outage != "both":
        assert browser.get(path).status_code == 404
    else:
        assert b"revocation could not be confirmed" in result.data
    assert browser.get("/logout").status_code == 302
    with store.connect(store.guard) as db:
        from minimoi_portal.native_review_store import digest
        assert db.execute("SELECT 1 FROM session WHERE hash=?", (digest(nonce),)).fetchone() is None


@pytest.mark.parametrize("outage", ["path", "guard"])
def test_review_outage_allows_portal_login(real_development, outage):
    from contextlib import closing
    fx = real_development
    app = fx["portal"].app
    store = app.extensions["native_review"].store
    browser = app.test_client()
    user = fx["users"]["lead"]
    with closing(sqlite3.connect(getattr(store, outage))) as db:
        db.execute("BEGIN IMMEDIATE")
        assert browser.post("/login", data={"username": user, "password": fx["password"]}).status_code == 302
        with browser.session_transaction() as current:
            assert current["user"]["username"] == user
            assert "native_review_session" not in current
    assert browser.get("/app/cos/native-reviews/" + fx["origin"]).status_code == 404


def test_session_guard_reopen_and_capacity(tmp_path):
    import time
    from contextlib import closing
    from minimoi_portal.native_review_store import Store
    store = Store(tmp_path / "private.sqlite")
    now = int(time.time())
    def issue(key, account="lead"):
        store.start_session(key, "route", account, "generation", now + 600)
    def valid(key, account="lead"):
        return store.session_valid(key, "route", account, "generation", now)
    issue("other", "coordinator")
    for i in range(5):
        issue(str(i))
    store = Store(store.path)
    assert not valid("0") and all(valid(str(i)) for i in range(1, 5))
    assert valid("other", "coordinator") and not valid("other")
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            issue("interrupted")
    assert not valid("interrupted")
    store.guard.unlink()
    store = Store(store.path)
    assert not valid("4") and not valid("other", "coordinator")


def test_offline_recovery_preserves_review(tmp_path):
    import time
    from contextlib import closing
    from minimoi_portal.native_review_store import Store
    store = Store(tmp_path / "host.sqlite")
    store.open_case("one", "route", "original", "owner", "cohort")
    with store.connect() as db:
        db.execute("UPDATE native_case SET delivered=1 WHERE id='one'")
    store.start_session("test", "route", "lead", "generation", int(time.time()) + 600)
    with closing(sqlite3.connect(store.guard)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            store.invalidate_sessions_offline()
    store.invalidate_sessions_offline()
    store.invalidate_sessions_offline()
    for target in (store.path, store.guard):
        with store.connect(target) as db:
            assert db.execute("SELECT count(*) FROM session").fetchone()[0] == 0
    assert store.case("one")["delivered"] == 1


def test_native_revocation_and_account_removal(real_development):
    import re
    from native_coordination import revoke_route

    fx = real_development
    app = fx["portal"].app
    path = "/app/cos/native-reviews/" + fx["origin"]
    client = app.test_client()
    client.post("/login", data={"username": fx["users"]["lead"], "password": fx["password"]})
    token = re.search(r'data-csrf="([^"]+)"', client.get(path).get_data(as_text=True)).group(1)
    headers = {"X-CSRF-Token": token, "X-Record-Mode": "on_record"}
    payload = {"action": "request", "revision": 0, "command": str(uuid4()), "brief": "Synthetic revocation proof"}
    assert client.post(path, headers=headers, json=payload).status_code == 200
    assert revoke_route(fx["pg"], fx["route"])
    replay = client.post(path, headers=headers, json=payload)
    assert replay.status_code == 409, replay.json
    oversight = client.get(path, headers={"Accept": "application/json"}).json["cases"]
    assert any(item.get("blocked") for item in oversight)
    users_file = fx["auth_dir"] / "users.json"
    previous = users_file.read_text()
    users_file.write_text(json.dumps({"users": [account for account in json.loads(previous)["users"]
                                                if account["username"] != fx["users"]["lead"]]}))
    try:
        assert client.get(path).status_code == 404
    finally:
        users_file.write_text(previous)


def test_switch_off_in_real_apps(real_development):
    import os
    import subprocess
    import sys

    fx = real_development
    off = """
import os
from pathlib import Path
from apscheduler.schedulers.background import BackgroundScheduler
BackgroundScheduler.start = lambda self, *args, **kwargs: None
from minimoi_portal import auth
auth.AUTH_DIR = Path(os.environ["NATIVE_FIXTURE_AUTH"])
from minimoi_portal.app import app
from domains.cos.chief_of_staff import app as cos
assert "native_review" not in app.extensions
assert not any("native_review" in route.endpoint for route in app.url_map.iter_rules())
assert not any("native_review" in route.endpoint for route in cos.url_map.iter_rules())
response = cos.test_client().get("/ui/confer")
assert response.status_code == 200 and "data-native-review-thread" not in response.get_data(as_text=True)
client = app.test_client()
assert client.post("/login", data={"username": "fixture-owner",
                                   "password": os.environ["NATIVE_FIXTURE_PASSWORD"]}).status_code == 302
assert client.get("/logout").status_code == 302
with client.session_transaction() as old:
    old["native_review_session"] = "previously-issued"
assert client.get("/logout").status_code == 503
assert client.get_cookie("session") is None
"""
    environ = os.environ.copy()
    environ.update({wire.FLAG: "0", "MINIMOI_NATIVE_REVIEW_CONFIG": "/invalid/path",
                    "NATIVE_FIXTURE_AUTH": str(fx["auth_dir"]), "NATIVE_FIXTURE_PASSWORD": fx["password"]})
    run = subprocess.run([sys.executable, "-B", "-c", off], env=environ, capture_output=True, text=True, timeout=20)
    assert run.returncode == 0, run.stdout + run.stderr
