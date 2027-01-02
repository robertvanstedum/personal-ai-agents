"""Production Service Assurance worker sign-in: restricted identity, not an owner, cannot approve."""
import hashlib
import json
from pathlib import Path

import pytest
from flask import Flask

from core import portal_assertion as PA
from minimoi_portal import assurance_signin, proxy

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "abcdef0123456789" * 4
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
PRODUCTION = {
    "MINIMOI_ENV": "prod",
    "MINIMOI_ROLE": "production",
    "BASE_URL": "https://minimoi.ai",
    "MINIMOI_ASSURANCE_SIGNIN_SHA256": HASH,
}


@pytest.fixture
def portal_client():
    from minimoi_portal.app import app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    return app.test_client()


def _open(monkeypatch, **over):
    for k, v in {**PRODUCTION, **over}.items():
        if v is None:
            monkeypatch.delenv(k, raising=False)
        else:
            monkeypatch.setenv(k, v)


def _user(client):
    with client.session_transaction() as sess:
        return sess.get("user")


def test_production_with_right_token_signs_in_restricted_worker(portal_client, monkeypatch):
    _open(monkeypatch)
    r = portal_client.post("/assurance/sign-in", headers={assurance_signin.HEADER: TOKEN})
    assert r.status_code == 200
    body = r.get_json()
    assert body == {"ok": True, "uat": True, "tier": "assurance"}
    user = _user(portal_client)
    assert user["username"] == "assurance-worker"
    assert user["tier"] == "assurance"
    assert user["tier"] != "owner"
    assert user["uat"] is True
    assert user["assurance"] is True
    assert assurance_signin.is_worker(user, PRODUCTION)


def test_production_door_is_closed_without_the_hash_or_on_staging(portal_client, monkeypatch):
    _open(monkeypatch, MINIMOI_ASSURANCE_SIGNIN_SHA256="")
    assert portal_client.post("/assurance/sign-in", headers={assurance_signin.HEADER: TOKEN}).status_code == 404
    _open(monkeypatch, MINIMOI_ENV="staging", MINIMOI_ROLE="standby", BASE_URL="https://dev.minimoi.ai")
    assert portal_client.post("/assurance/sign-in", headers={assurance_signin.HEADER: TOKEN}).status_code == 404
    _open(monkeypatch)
    assert portal_client.post("/uat/sign-in", headers={"X-MiniMoi-UAT-Token": TOKEN}).status_code == 404
    assert portal_client.get("/assurance/sign-in").status_code == 404


def test_worker_identity_cannot_approve_or_open_owner_pages(portal_client, monkeypatch):
    _open(monkeypatch)
    assert portal_client.post("/assurance/sign-in", headers={assurance_signin.HEADER: TOKEN}).status_code == 200
    approve = portal_client.post("/app/cos/work-cards/approve", json={"id": "fixture"})
    assert approve.status_code in {302, 401, 403, 404}
    if approve.status_code == 302:
        assert "/login" in (approve.headers.get("Location") or "")
    owner_page = portal_client.get("/app/cos/")
    assert owner_page.status_code in {302, 401, 403}
    queue = portal_client.get("/guild-next/api/v1/queue")
    assert queue.status_code in {403, 404}


def test_production_worker_cos_claim_marks_the_chat(tmp_path, monkeypatch):
    _open(monkeypatch)
    key = tmp_path / "cos-owner.key"
    key.write_text("kid1:" + "s" * 40 + "\n")
    monkeypatch.setenv("PORTAL_COS_OWNER_KEY_FILE", str(key))
    monkeypatch.setenv("PORTAL_COS_OWNER_ENV", "prod")

    def claims(user):
        with Flask(__name__).test_request_context("/app/cos/ui/history/conversations", method="POST"):
            header = proxy._cos_owner_assertion(user, "/ui/history/conversations", b"{}")
        return json.loads(PA.unb64(header.split(".")[1]))

    worker = assurance_signin.worker_session_user()
    assert claims(worker)["uat"] is True
    assert claims(worker)["sub"] == "assurance:assurance-worker"
    assert "uat" not in claims({"username": "robert", "tier": "owner"})
    assert claims({"username": "robert", "tier": "owner"})["sub"] == "owner:robert"


def test_production_worker_cos_writes_may_be_signed_only_for_chat_paths(monkeypatch):
    _open(monkeypatch)
    worker = assurance_signin.worker_session_user()
    owner = {"username": "robert", "tier": "owner"}
    assert assurance_signin.cos_write_may_be_signed(owner, "ui/send", "POST", PRODUCTION)
    assert assurance_signin.cos_write_may_be_signed(worker, "ui/send", "POST", PRODUCTION)
    assert assurance_signin.cos_write_may_be_signed(worker, "ui/history/conversations", "POST", PRODUCTION)
    assert not assurance_signin.cos_write_may_be_signed(worker, "ui/queue", "POST", PRODUCTION)
    assert not assurance_signin.cos_write_may_be_signed(worker, "work-cards/approve", "POST", PRODUCTION)
    assert not assurance_signin.cos_write_may_be_signed({"tier": "guest"}, "ui/send", "POST", PRODUCTION)


def test_production_overlay_does_not_configure_owner_login_or_uat():
    text = (ROOT / "docker-compose.assurance.prod.yml").read_text()
    assert "assurance-signin-token" in text
    assert "assurance-owner" not in text
    assert "MINIMOI_UAT_SIGNIN_SHA256" not in text
    assert "/login" not in text
    deploy = (ROOT / "scripts/deploy.sh").read_text()
    scoped = (ROOT / "scripts/operations/deploy_scoped_release.sh").read_text()
    assert "docker-compose.assurance.prod.yml" in deploy
    assert "Dockerfile.assurance" in deploy
    assert "docker-compose.assurance.prod.yml" in scoped
    assert "Dockerfile.assurance" in scoped
    assert "org.opencontainers.image.revision" in scoped
    transport = (ROOT / "services/assurance/dev_transport.py").read_text()
    assert "/assurance/sign-in" in transport
    assert "/login" not in transport
    assert "assurance_owner" in transport  # refused if present
    proxy = (ROOT / "minimoi_portal/proxy.py").read_text()
    assert "cos_write_may_be_signed" in proxy
