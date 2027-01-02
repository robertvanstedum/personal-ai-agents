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


def test_guest_keeps_saved_scans_and_library_page(portal_client, forwarded):
    _as(portal_client, GUEST)
    assert portal_client.get("/interests/2026/scans/index.html").status_code == 200
    assert portal_client.get("/curator_library.html").status_code == 200
    assert [p for _, p in forwarded] == ["interests/2026/scans/index.html", "curator_library.html"]


def test_link_user_gets_no_curator_page_at_all(portal_client, forwarded):
    _as(portal_client, LINK_USER)
    assert portal_client.get("/interests/2026/scans/index.html").status_code == 403
    assert portal_client.get("/curator_library.html").status_code == 403
    assert forwarded == []


@pytest.mark.parametrize("path", [
    "api/google/latest-transcript", "api/google/auth", "api/google/status",
    "api/whereby-join", "api/tutor-brief/suggestion", "api/tutor-brief/generate",
])
def test_german_guest_refused_installation_routes_at_the_portal(portal_client, forwarded, path):
    _as(portal_client, GUEST)
    assert portal_client.get("/app/german/" + path).status_code == 403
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
]


@pytest.fixture
def german(monkeypatch):
    def unreachable(*args, **kwargs):
        raise AssertionError("reached the installation's data without the owner")

    monkeypatch.setattr(html_server, "_get_google_credentials", unreachable)
    monkeypatch.setattr(html_server, "get_last_human_session_suggestion", unreachable)
    monkeypatch.setattr(html_server, "WHEREBY_HOST_URL", "https://room.example.test/host")
    return html_server.app.test_client()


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
