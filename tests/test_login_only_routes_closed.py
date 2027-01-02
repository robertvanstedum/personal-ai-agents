"""Attack tests: routes that used to need only a sign-in now need the right to what is behind them.

Serves specs/login-only-routes-closed.md. Each case is an account that must be
refused, plus the account that must still get through, so the gate is shown to close and not to break.
"""
import pytest

import minimoi_portal.app as portal_app
from domains.german import html_server

OWNER = {"username": "owner", "tier": "owner"}
FAMILY = {"username": "relative", "tier": "family"}
GUEST = {"username": "visitor", "tier": "guest"}
# A person let in by a one-time link for one language domain: guest tier with an account id.
LINK_USER = {"username": "learner@example.test", "tier": "guest", "auth_id": 42}

# Top-level URLs that forward to the Curator backend, as (method, url, backend path).
CURATOR_DOORS = [
    ("get", "/api/library", "api/library"),
    ("post", "/api/research/generate-scan", "api/research/generate-scan"),
    ("delete", "/api/research/leanings/1", "api/research/leanings/1"),
    ("get", "/research/dashboard", "research/dashboard"),
    ("post", "/feedback", "feedback"),
    ("get", "/feedback?action=save&rank=1", "feedback"),
    ("get", "/curator_priorities.html", "curator_priorities.html"),
    ("get", "/curator_index.html", "curator_index.html"),
    ("get", "/curator_intelligence.html", "curator_intelligence.html"),
    ("get", "/research", "research"),
    ("get", "/research/", "research"),
    ("get", "/api/briefing", "api/briefing"),
    ("get", "/api/intelligence/latest", "api/intelligence/latest"),
]


@pytest.fixture
def forwarded(monkeypatch):
    """Record what the portal forwards, without a backend."""
    calls = []

    def fake(backend, path, prefix, user=None, **kwargs):
        calls.append((backend, path))
        return "forwarded", 200

    monkeypatch.setattr(portal_app._proxy, "proxy_to", fake)
    return calls


@pytest.fixture(autouse=True)
def _signed_out_afterwards(portal_client):
    """The portal client is shared by the whole run: leave it signed out, as the next test file expects."""
    yield
    with portal_client.session_transaction() as sess:
        sess.clear()


def _as(client, user):
    with client.session_transaction() as sess:
        sess["user"] = dict(user)


@pytest.mark.parametrize("method,url,_path", CURATOR_DOORS)
@pytest.mark.parametrize("user", [GUEST, LINK_USER], ids=["guest", "link-user"])
def test_curator_doors_refuse_guests_and_link_users(portal_client, forwarded, user, method, url, _path):
    _as(portal_client, user)
    r = getattr(portal_client, method)(url)
    assert r.status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("method,url,path", CURATOR_DOORS)
@pytest.mark.parametrize("user", [OWNER, FAMILY], ids=["owner", "family"])
def test_curator_doors_still_open_to_curator_members(portal_client, forwarded, user, method, url, path):
    _as(portal_client, user)
    r = getattr(portal_client, method)(url)
    assert r.status_code == 200
    assert forwarded == [(portal_app._cfg.CURATOR_BACKEND, path)]


def test_guest_is_forwarded_for_the_guest_paths_only(portal_client, forwarded):
    """What the portal lets a guest through to. (Where the backend answers with a redirect to a page
    outside this list, such as the scans index, the guest lands on the briefing: see the build spec.)"""
    _as(portal_client, GUEST)
    for url in ("/interests/2026/deep-dives/example.html", "/curator_library.html", "/curator_briefing.html",
                "/app/curator/briefing", "/app/curator/static/app.css"):
        assert portal_client.get(url).status_code == 200, url
    assert [p for _, p in forwarded] == ["interests/2026/deep-dives/example.html", "curator_library.html",
                                         "curator_briefing.html", "briefing", "static/app.css"]


@pytest.mark.parametrize("path", ["briefingfoo", "briefing/../api/library", "curator_library", "curator_libraryX.html",
                                  "scans-dives", "api/library"])
def test_guest_page_names_are_matched_whole(portal_client, forwarded, path):
    _as(portal_client, GUEST)
    r = portal_client.get("/app/curator/" + path)
    assert r.status_code in (302, 308, 404)
    assert forwarded == []


def test_link_user_gets_no_curator_page_at_all(portal_client, forwarded):
    _as(portal_client, LINK_USER)
    assert portal_client.get("/interests/2026/scans/index.html").status_code == 403
    assert portal_client.get("/curator_library.html").status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("path", [
    "api/google/latest-transcript", "api/google/auth", "api/google/status",
    "api/whereby-join", "api/tutor-brief/suggestion", "api/tutor-brief/generate", "api/send-to-telegram",
])
@pytest.mark.parametrize("method", ["get", "post"])
def test_german_guest_refused_installation_routes_at_the_portal(portal_client, forwarded, method, path):
    _as(portal_client, GUEST)
    assert getattr(portal_client, method)("/app/german/" + path).status_code == 403
    assert forwarded == []


def test_german_guest_keeps_practice_api(portal_client, forwarded):
    _as(portal_client, GUEST)
    assert portal_client.post("/app/german/api/translate").status_code == 200
    assert forwarded == [(portal_app._cfg.GERMAN_BACKEND, "api/translate")]


def test_german_owner_reaches_installation_routes(portal_client, forwarded):
    _as(portal_client, OWNER)
    assert portal_client.get("/app/german/api/google/latest-transcript").status_code == 200
    assert forwarded == [(portal_app._cfg.GERMAN_BACKEND, "api/google/latest-transcript")]


# The German backend is the second gate: it must refuse on its own, whatever the portal let through.
GERMAN_OWNER_ROUTES = [
    ("get", "/api/google/latest-transcript"),
    ("get", "/api/whereby-join"),
    ("get", "/api/tutor-brief/suggestion"),
    ("post", "/api/tutor-brief/generate"),
    ("post", "/api/send-to-telegram"),
]


@pytest.fixture
def german(monkeypatch):
    def unreachable(*args, **kwargs):
        raise AssertionError("reached the installation's data without the owner")

    monkeypatch.setattr(html_server, "_get_google_credentials", unreachable)
    monkeypatch.setattr(html_server, "get_last_human_session_suggestion", unreachable)
    monkeypatch.setattr(html_server, "WHEREBY_HOST_URL", "https://room.example.test/host")
    import requests
    monkeypatch.setattr(requests, "post", unreachable)
    return html_server.app.test_client()


def test_german_backend_leaves_google_sign_in_status_ungated(german, monkeypatch):
    """Known gap, stated in the build spec: the sign-in routes return here without the portal, so the
    backend does not gate them and the portal is their only gate. If this starts failing, update the spec."""
    monkeypatch.setattr(html_server, "get_secret", lambda *args, **kwargs: None)
    r = german.get("/api/google/status", headers={"X-Minimoi-User-Tier": "guest"})
    assert r.status_code == 200
    assert set(r.get_json()) == {"configured", "authed"}


def test_german_family_is_still_forwarded_to_google_sign_in(portal_client, forwarded):
    """The other half of the same stated gap: the portal refuses these to guests only."""
    _as(portal_client, FAMILY)
    assert portal_client.get("/app/german/api/google/auth").status_code == 200
    assert [p for _, p in forwarded] == ["api/google/auth"]


@pytest.mark.parametrize("method,path", [("post", "api/send-to-telegram"), ("post", "api/tutor-brief/generate"),
                                         ("get", "api/tutor-brief/suggestion"), ("get", "api/whereby-join")])
def test_german_owner_is_forwarded_for_every_owner_route(portal_client, forwarded, method, path):
    _as(portal_client, OWNER)
    assert getattr(portal_client, method)("/app/german/" + path).status_code == 200
    assert [p for _, p in forwarded] == [path]


@pytest.mark.parametrize("path", ["lesen", "api/personas", "api/send-to-telegram"])
def test_link_user_reaches_nothing_in_german(portal_client, forwarded, path):
    _as(portal_client, LINK_USER)
    assert portal_client.get("/app/german/" + path).status_code == 403
    assert forwarded == []


PT_TELEGRAM = ["/api/pt/send-telegram", "/api/pt/send-prompt-telegram"]


@pytest.fixture
def portuguese(monkeypatch):
    from domains.portuguese import html_server as pt

    def unreachable(*args, **kwargs):
        raise AssertionError("a refused request reached Telegram or the secret store")

    import requests
    monkeypatch.setattr(requests, "post", unreachable)
    monkeypatch.setattr(pt, "get_secret", unreachable)
    return pt.app.test_client()


@pytest.mark.parametrize("path", PT_TELEGRAM)
@pytest.mark.parametrize("tier", ["guest", "family", "admin", None])
def test_portuguese_backend_sends_to_telegram_for_the_owner_only(portuguese, tier, path):
    headers = {"X-Minimoi-User-Tier": tier} if tier else {}
    r = portuguese.post(path, json={"prompt": "x", "feedback": {}}, headers=headers)
    assert r.status_code == 403


@pytest.mark.parametrize("path", PT_TELEGRAM)
def test_portuguese_backend_lets_the_owner_send(monkeypatch, path):
    from domains.portuguese import html_server as pt
    import requests
    sent = []
    monkeypatch.setattr(pt, "get_secret", lambda *a, **k: "test-token")
    monkeypatch.setattr(requests, "post", lambda *a, **k: sent.append(1) or type("R", (), {"ok": True, "text": ""})())
    r = pt.app.test_client().post(path, json={"prompt": "x", "feedback": {"overall_summary": "s"}},
                                  headers={"X-Minimoi-User-Tier": "owner"})
    assert r.status_code == 200 and sent == [1]


@pytest.mark.parametrize("method,url", GERMAN_OWNER_ROUTES)
@pytest.mark.parametrize("tier", ["guest", "family", "admin", None], ids=["guest", "family", "admin", "no-header"])
def test_german_backend_refuses_everyone_but_the_owner(german, tier, method, url):
    headers = {"X-Minimoi-User-Tier": tier} if tier else {}
    r = getattr(german, method)(url, headers=headers)
    assert r.status_code == 403
    assert "room.example.test" not in r.headers.get("Location", "")


def test_german_backend_lets_the_owner_through(monkeypatch):
    monkeypatch.setattr(html_server, "WHEREBY_HOST_URL", "https://room.example.test/host")
    monkeypatch.setattr(html_server, "get_last_human_session_suggestion", lambda: "next time")
    client = html_server.app.test_client()
    owner = {"X-Minimoi-User-Tier": "owner"}
    assert client.get("/api/whereby-join", headers=owner).status_code == 302
    assert client.get("/api/tutor-brief/suggestion", headers=owner).get_json() == {"suggestion": "next time"}
