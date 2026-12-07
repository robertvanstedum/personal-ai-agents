"""The portal's push routes (#787): sw.js and the manifest without sign-in, owner-only JSON routes with CSRF, Chief of
Staff's bearer door, and nothing at all with MINIMOI_PUSH off. Loads the real minimoi_portal/app.py (floor_helpers)."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guild" / "shop_floor"))

from floor_helpers import GUEST, OWNER, load_portal  # noqa: E402
from minimoi_portal import push as push_mod  # noqa: E402
from push_fakes import FakePushService, make_key, subscription  # noqa: E402

PYTEST_FIXTURES = (load_portal,)
COS_TOKEN = "q" * 40 + "-cos-push-test-token"
OTHER_TOKEN = "z" * 40 + "-other-test-token"


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


@pytest.fixture
def pushed(load_portal, monkeypatch, tmp_path):
    path, public = make_key(tmp_path / "secrets")
    monkeypatch.setenv("MINIMOI_PUSH", "on")
    monkeypatch.setenv("MINIMOI_PUSH_DIR", str(tmp_path / "push"))
    monkeypatch.setenv("MINIMOI_PUSH_VAPID_KEY_FILE", str(path))
    monkeypatch.setenv("MINIMOI_PUSH_VAPID_PUBLIC", public)
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_TOKENS",
                       f"chief-of-staff:{_digest(COS_TOKEN)},codex:{_digest(OTHER_TOKEN)}")
    portal = load_portal()
    svc = push_mod.current()
    fake = FakePushService()
    svc._seal, svc._post = fake.seal, fake.post
    portal.extra.update(service=svc, fake=fake, public=public)
    yield portal
    monkeypatch.setattr(push_mod, "_SERVICE", None)
    monkeypatch.setattr(push_mod, "_WATCHER", None)


def _write(client, token, **extra):
    headers = {"X-CSRF-Token": token, "Sec-Fetch-Site": "same-origin"}
    headers.update(extra)
    return headers


def _owner_with_token(portal):
    client = portal.owner()
    return client, portal.csrf(client)


def test_service_worker_and_manifest_need_no_sign_in(pushed):
    client = pushed.client()                                     # signed out
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.mimetype == "text/javascript"
    assert sw.headers["Service-Worker-Allowed"] == "/" and "Location" not in sw.headers
    text = sw.get_data(as_text=True)
    assert "addEventListener('push'" in text and "event.waitUntil(self.registration.showNotification" in text
    assert "notificationclick" in text and "'fetch'" not in text and "caches" not in text
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200 and manifest.mimetype == "application/manifest+json"
    data = manifest.get_json(force=True)
    assert data["display"] == "standalone" and data["name"] == "mini-moi"
    assert data["start_url"].startswith("/guild-next/guild")


def test_owner_routes_answer_json_401_and_403(pushed):
    for path in ("/push/v1/key", "/push/v1/status"):
        assert pushed.client().get(path).status_code == 401
        assert pushed.guest().get(path).status_code == 403
    for path in ("/push/v1/subscribe", "/push/v1/unsubscribe", "/push/v1/seen", "/push/v1/test"):
        r = pushed.client().post(path, json={})
        assert r.status_code == 401 and "Location" not in r.headers
        assert pushed.guest().post(path, json={}).status_code == 403
    r = pushed.owner().get("/push/v1/key")
    assert r.status_code == 200 and r.get_json() == {"public_key": pushed.extra["public"]}


def test_writes_need_the_csrf_token_json_and_same_origin(pushed):
    client, token = _owner_with_token(pushed)
    body = {"subscription": subscription(1), "device": "phone-0001"}
    assert client.post("/push/v1/subscribe", json=body).status_code == 403
    assert client.post("/push/v1/subscribe", json=body, headers=_write(client, "wrong")).status_code == 403
    assert client.post("/push/v1/subscribe", json=body,
                       headers=_write(client, token, **{"Sec-Fetch-Site": "cross-site"})).status_code == 403
    assert client.post("/push/v1/subscribe", data="x", headers=_write(client, token)).status_code == 403   # not JSON
    assert pushed.extra["service"].store.count() == 0
    r = client.post("/push/v1/subscribe", json=body, headers=_write(client, token))
    assert r.status_code == 200 and r.get_json()["new"] is True
    assert pushed.extra["service"].store.count() == 1


def test_confers_csrf_token_works_too(pushed):
    client = pushed.owner()
    with client.session_transaction() as sess:
        sess["cos_web_csrf"] = "confer-token-" + "k" * 30
    r = client.post("/push/v1/seen", json={"partner": "chief_of_staff", "conversation_id": "cosc-0123456789ab"},
                    headers=_write(client, "confer-token-" + "k" * 30))
    assert r.status_code == 200
    import minimoi_portal.app as app_module
    assert app_module.COS_CSRF_SESSION_KEY == "cos_web_csrf"                # the literal app.py passes


def test_subscribe_status_seen_test_unsubscribe(pushed):
    client, token = _owner_with_token(pushed)
    sub = subscription(1)
    assert client.post("/push/v1/subscribe", json={"subscription": {"endpoint": "https://evil.example/x"}},
                       headers=_write(client, token)).status_code == 400
    device_id = client.post("/push/v1/subscribe", json={"subscription": sub, "device": "phone-0001"},
                            headers=_write(client, token)).get_json()["device_id"]
    status = client.get("/push/v1/status")
    assert status.status_code == 200 and status.headers["Cache-Control"] == "no-store, private"
    shown = status.get_data(as_text=True)
    assert sub["endpoint"] not in shown and sub["keys"]["auth"] not in shown
    assert status.get_json()["devices"] == 1 and status.get_json()["device_ids"] == [device_id]
    assert client.post("/push/v1/seen", json={"partner": "grok", "conversation_id": "x"},
                       headers=_write(client, token)).status_code == 400
    assert client.post("/push/v1/seen", json={"partner": "master_craftsman", "conversation_id": "c-aaaaaaaaaaaa"},
                       headers=_write(client, token)).get_json() == {"ok": True}
    assert pushed.extra["service"].raise_message("master_craftsman", "c-aaaaaaaaaaaa", "floor-9") == "visible"
    r = client.post("/push/v1/test", json={}, headers=_write(client, token))
    assert r.get_json() == {"outcome": "sent"} and len(pushed.extra["fake"].posted) == 1
    assert client.post("/push/v1/unsubscribe", json={"device": "phone-0001"},
                       headers=_write(client, token)).get_json() == {"removed": 1}
    assert pushed.extra["service"].store.count() == 0


def _raise(client, body, token=COS_TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.post("/internal/push/v1/raise", json=body, headers=headers)


def test_chief_of_staffs_door_takes_only_her_token(pushed):
    pushed.extra["service"].store.upsert("robert", subscription(1), 1.0)
    client = pushed.client()
    body = {"partner": "chief_of_staff", "conversation_id": "cosc-0123456789ab", "message_id": "t-" + "b" * 32}
    assert _raise(client, body, token=None).status_code == 401
    assert _raise(client, body, token="y" * 60).status_code == 401
    assert _raise(client, body, token=OTHER_TOKEN).status_code == 401           # a valid token of another agent
    assert _raise(client, dict(body, partner="master_craftsman")).status_code == 400
    assert _raise(client, dict(body, text="never sent")).status_code == 400
    r = _raise(client, body)
    assert r.status_code == 200 and r.get_json() == {"outcome": "sent"}
    assert _raise(client, body).get_json() == {"outcome": "duplicate"}
    message = pushed.extra["fake"].payloads[0]["notification"]
    assert message["title"] == "Chief of Staff" and message["navigate"].endswith("/app/cos/?c=cosc-0123456789ab")


def test_push_off_registers_nothing(load_portal, monkeypatch):
    monkeypatch.delenv("MINIMOI_PUSH", raising=False)
    portal = load_portal()
    assert push_mod.current() is None
    names = set(portal.app.view_functions)
    assert not {"push_service_worker", "push_manifest", "push_key", "push_raise"} & names
    assert not [r.rule for r in portal.app.url_map.iter_rules() if "push" in r.rule or r.rule == "/sw.js"]
    r = portal.client().get("/sw.js")                                     # today: the sign-in catch-all
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    push_mod.start()
    assert push_mod._THREAD is None or not push_mod._THREAD.is_alive()
