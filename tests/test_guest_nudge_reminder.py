"""Behaviour tests for the #821 guest-access Telegram reminder improvements.

Covers: portal link in the message, HTML escaping, last_nudged_at timing,
snooze route (CSRF, owner-only), and Loop G snoozed-request filtering.
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

# ── chief_of_staff.py raises RuntimeError at import without DATABASE_URL.
# Set a dummy value on the TEST side only (the db is mocked).
os.environ.setdefault("DATABASE_URL", "postgresql://localhost/dummy_test_db")

ROOT = os.path.dirname(os.path.dirname(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from domains.cos.chief_of_staff import _portal_link, _run_guest_nudge_check  # noqa: E402


# ── Link helper ───────────────────────────────────────────────────────────────

class TestPortalLink:
    def test_default_base_url(self, monkeypatch):
        monkeypatch.delenv("BASE_URL", raising=False)
        assert _portal_link("/guild/operate") == "https://minimoi.ai/guild/operate"

    def test_custom_base_url(self, monkeypatch):
        monkeypatch.setenv("BASE_URL", "https://staging.example.com")
        assert _portal_link("/guild/operate") == "https://staging.example.com/guild/operate"

    def test_trailing_slash_stripped(self, monkeypatch):
        monkeypatch.setenv("BASE_URL", "https://staging.example.com/")
        assert _portal_link("/guild/operate") == "https://staging.example.com/guild/operate"


# ── Loop G nudge function ────────────────────────────────────────────────────

def _make_stale_rows(names):
    """Build RealDictCursor-like rows for the SELECT."""
    return [{"id": i + 1, "name": n} for i, n in enumerate(names)]


def _fake_db_context(rows):
    """Return a context-manager mock for _db() that yields a conn with a cursor."""
    cur = MagicMock()
    cur.fetchall.return_value = rows
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)

    conn = MagicMock()
    conn.cursor.return_value = cur
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    return conn, cur


class TestLoopGLink:
    """The sent text must carry the full URL built from BASE_URL."""

    def test_message_contains_portal_link_default(self, monkeypatch):
        monkeypatch.delenv("BASE_URL", raising=False)
        sent_text = self._run_and_capture(monkeypatch)
        assert "https://minimoi.ai/guild/operate" in sent_text

    def test_message_contains_portal_link_overridden(self, monkeypatch):
        monkeypatch.setenv("BASE_URL", "https://staging.example.com/")
        sent_text = self._run_and_capture(monkeypatch)
        assert "https://staging.example.com/guild/operate" in sent_text

    def test_no_bare_guild_token(self, monkeypatch):
        monkeypatch.delenv("BASE_URL", raising=False)
        sent_text = self._run_and_capture(monkeypatch)
        # The only "/guild" in the text must be part of the full URL
        for part in sent_text.split():
            if "/guild" in part:
                assert part.startswith("https://"), f"bare /guild token found: {part}"

    def _run_and_capture(self, monkeypatch):
        rows = _make_stale_rows(["Alice"])
        conn, cur = _fake_db_context(rows)

        call_count = [0]
        def db_ctx():
            call_count[0] += 1
            if call_count[0] == 1:
                return _CtxMgr(conn)
            # Second call: the UPDATE after send
            conn2, _ = _fake_db_context([])
            return _CtxMgr(conn2)

        monkeypatch.setattr("domains.cos.chief_of_staff._db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)

        captured = {}

        def mock_post(url, json=None, **kwargs):
            captured["text"] = json["text"]
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            return resp

        monkeypatch.setattr("requests.post", mock_post)
        monkeypatch.setattr("domains.cos.chief_of_staff.requests.post", mock_post)
        with patch("utils.telegram.get_cos_token", return_value="fake-token"), \
             patch("utils.telegram.get_chat_id", return_value="12345"):
            _run_guest_nudge_check()

        return captured["text"]


class _CtxMgr:
    """Minimal context manager wrapper for the _db() mock."""
    def __init__(self, obj):
        self._obj = obj
    def __enter__(self):
        return self._obj.__enter__()
    def __exit__(self, *a):
        return self._obj.__exit__(*a)


# ── HTML escaping ─────────────────────────────────────────────────────────────

class TestEscaping:
    def test_html_chars_are_escaped(self, monkeypatch):
        """A guest name like <b>&"x" must appear escaped in the sent text."""
        rows = _make_stale_rows(['<b>&"x"'])
        conn, cur = _fake_db_context(rows)

        call_count = [0]
        def db_ctx():
            call_count[0] += 1
            if call_count[0] == 1:
                return _CtxMgr(conn)
            conn2, _ = _fake_db_context([])
            return _CtxMgr(conn2)

        monkeypatch.setattr("domains.cos.chief_of_staff._db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)

        captured = {}

        def mock_post(url, json=None, **kwargs):
            captured["text"] = json["text"]
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            return resp

        monkeypatch.setattr("requests.post", mock_post)
        monkeypatch.setattr("domains.cos.chief_of_staff.requests.post", mock_post)
        with patch("utils.telegram.get_cos_token", return_value="fake-token"), \
             patch("utils.telegram.get_chat_id", return_value="12345"):
            _run_guest_nudge_check()

        text = captured["text"]
        assert "&lt;b&gt;" in text
        assert "&amp;" in text
        assert '<b>&"x"' not in text  # raw chars must NOT appear unescaped


# ── last_nudged_at timing ────────────────────────────────────────────────────

class TestLastNudgedAt:
    def test_not_updated_when_send_fails(self, monkeypatch):
        rows = _make_stale_rows(["Alice"])
        conn, cur = _fake_db_context(rows)

        monkeypatch.setattr("domains.cos.chief_of_staff._db", lambda: _CtxMgr(conn))
        monkeypatch.setattr("utils.role.is_production", lambda: True)

        def mock_post(url, json=None, **kwargs):
            raise ConnectionError("send failed")

        monkeypatch.setattr("requests.post", mock_post)
        monkeypatch.setattr("domains.cos.chief_of_staff.requests.post", mock_post)
        with patch("utils.telegram.get_cos_token", return_value="fake-token"), \
             patch("utils.telegram.get_chat_id", return_value="12345"):
            _run_guest_nudge_check()

        # The cursor should NOT have executed an UPDATE (only the SELECT)
        calls = [str(c) for c in cur.execute.call_args_list]
        update_calls = [c for c in calls if "last_nudged_at" in c]
        assert update_calls == [], "last_nudged_at should not be updated when send fails"

    def test_updated_when_send_succeeds(self, monkeypatch):
        rows = _make_stale_rows(["Alice"])
        conn, cur = _fake_db_context(rows)

        call_count = [0]
        update_cur = MagicMock()

        def db_ctx():
            call_count[0] += 1
            if call_count[0] == 1:
                return _CtxMgr(conn)
            # Second call for UPDATE
            conn2 = MagicMock()
            update_cur.__enter__ = lambda s: s
            update_cur.__exit__ = MagicMock(return_value=False)
            conn2.cursor.return_value = update_cur
            conn2.__enter__ = lambda s: s
            conn2.__exit__ = MagicMock(return_value=False)
            return _CtxMgr(conn2)

        monkeypatch.setattr("domains.cos.chief_of_staff._db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)

        def mock_post(url, json=None, **kwargs):
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            return resp

        monkeypatch.setattr("requests.post", mock_post)
        monkeypatch.setattr("domains.cos.chief_of_staff.requests.post", mock_post)
        with patch("utils.telegram.get_cos_token", return_value="fake-token"), \
             patch("utils.telegram.get_chat_id", return_value="12345"):
            _run_guest_nudge_check()

        update_calls = [str(c) for c in update_cur.execute.call_args_list]
        assert any("last_nudged_at" in c for c in update_calls), \
            "last_nudged_at should be updated after successful send"


# ── Snooze route ──────────────────────────────────────────────────────────────

@pytest.fixture
def owner_client():
    """A portal test client logged in as owner."""
    from minimoi_portal.app import app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    app.config["WTF_CSRF_ENABLED"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "robert", "tier": "owner"}
    return client


@pytest.fixture
def guest_client():
    """A portal test client logged in as a non-owner guest."""
    from minimoi_portal.app import app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user"] = {"username": "guest1", "tier": "guest"}
    return client


@pytest.fixture
def anon_client():
    """A portal test client with no session."""
    from minimoi_portal.app import app
    app.config["TESTING"] = True
    app.config["SESSION_COOKIE_SECURE"] = False
    return app.test_client()


class TestSnoozeRoute:
    def test_owner_with_csrf_sets_snoozed_until(self, owner_client, monkeypatch):
        executed = []

        def fake_execute(sql, params=None, *, returning=False):
            executed.append((sql, params))
            return None

        monkeypatch.setattr("minimoi_portal.app._guild_db_execute", fake_execute)

        # First get a CSRF token
        csrf_token = None
        with owner_client.session_transaction() as sess:
            import secrets as _s
            csrf_token = _s.token_urlsafe(24)
            sess["operate_csrf"] = csrf_token

        resp = owner_client.post(
            "/guild/guest-requests/42/snooze",
            data={"csrf_token": csrf_token, "days": "7"},
        )
        assert resp.status_code == 302
        assert len(executed) == 1
        sql, params = executed[0]
        assert "snoozed_until" in sql
        assert 42 in params
        assert 7 in params

    def test_missing_csrf_is_refused(self, owner_client, monkeypatch):
        monkeypatch.setattr("minimoi_portal.app._guild_db_execute", MagicMock())
        resp = owner_client.post(
            "/guild/guest-requests/42/snooze",
            data={"days": "7"},
        )
        assert resp.status_code == 403

    def test_non_owner_is_refused(self, guest_client, monkeypatch):
        monkeypatch.setattr("minimoi_portal.app._guild_db_execute", MagicMock())
        resp = guest_client.post(
            "/guild/guest-requests/42/snooze",
            data={"csrf_token": "anything", "days": "7"},
        )
        # _require_owner redirects non-owners to login
        assert resp.status_code == 302
        assert "/login" in resp.headers.get("Location", "")

    def test_unauthenticated_is_refused(self, anon_client, monkeypatch):
        monkeypatch.setattr("minimoi_portal.app._guild_db_execute", MagicMock())
        resp = anon_client.post(
            "/guild/guest-requests/42/snooze",
            data={"csrf_token": "anything", "days": "7"},
        )
        assert resp.status_code == 302
        assert "/login" in resp.headers.get("Location", "")


class TestOperatePageSnoozeButton:
    def test_snooze_button_rendered_per_pending_request(self, owner_client, monkeypatch):
        fake_requests = [
            {"id": 1, "name": "Alice", "email": "a@x.test", "reason": "", "domain": "portuguese",
             "requested_at": datetime(2026, 1, 1, tzinfo=timezone.utc), "status": "requested",
             "actioned_at": None, "snoozed_until": None},
            {"id": 2, "name": "Bob", "email": "b@x.test", "reason": "", "domain": "portuguese",
             "requested_at": datetime(2026, 1, 2, tzinfo=timezone.utc), "status": "requested",
             "actioned_at": None, "snoozed_until": None},
        ]
        monkeypatch.setattr("minimoi_portal.app._get_guest_requests", lambda: fake_requests)
        monkeypatch.setattr("minimoi_portal.app._auth.list_guests", lambda: [])
        monkeypatch.setattr("minimoi_portal.app._auth.load_reset_requests", lambda: [])

        resp = owner_client.get("/guild/operate")
        html_text = resp.data.decode()
        # Each pending request should have a Snooze button
        assert html_text.count("/snooze") == 2
        assert "Snooze 7d" in html_text


# ── Loop G snoozed filtering ─────────────────────────────────────────────────

class TestLoopGSnoozedFiltering:
    """Verify the SQL query filters out snoozed requests."""

    def test_query_includes_snoozed_until_filter(self, monkeypatch):
        """The query must contain the snoozed_until condition."""
        rows = _make_stale_rows(["Alice"])
        conn, cur = _fake_db_context(rows)

        call_count = [0]
        def db_ctx():
            call_count[0] += 1
            if call_count[0] == 1:
                return _CtxMgr(conn)
            conn2, _ = _fake_db_context([])
            return _CtxMgr(conn2)

        monkeypatch.setattr("domains.cos.chief_of_staff._db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)

        def mock_post(url, json=None, **kwargs):
            resp = MagicMock()
            resp.raise_for_status = MagicMock()
            return resp

        monkeypatch.setattr("requests.post", mock_post)
        monkeypatch.setattr("domains.cos.chief_of_staff.requests.post", mock_post)
        with patch("utils.telegram.get_cos_token", return_value="fake-token"), \
             patch("utils.telegram.get_chat_id", return_value="12345"):
            _run_guest_nudge_check()

        # Verify the SQL query executed on the cursor includes the snoozed_until filter
        select_call = str(cur.execute.call_args_list[0])
        assert "snoozed_until" in select_call
