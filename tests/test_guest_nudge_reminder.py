"""Guest-access reminder (#821): link, escaping, snooze, last_nudged_at timing."""
import html
import os
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# 1. Shared link helper (_portal_url)
# ---------------------------------------------------------------------------

def test_portal_url_default(monkeypatch):
    monkeypatch.delenv("BASE_URL", raising=False)
    from domains.cos.chief_of_staff import _portal_url
    assert _portal_url("/guild/operate") == "https://minimoi.ai/guild/operate"


def test_portal_url_from_env(monkeypatch):
    monkeypatch.setenv("BASE_URL", "https://dev.minimoi.ai")
    from domains.cos.chief_of_staff import _portal_url
    assert _portal_url("/guild/operate") == "https://dev.minimoi.ai/guild/operate"


def test_portal_url_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("BASE_URL", "https://minimoi.ai/")
    from domains.cos.chief_of_staff import _portal_url
    assert _portal_url("/guild/operate") == "https://minimoi.ai/guild/operate"


# ---------------------------------------------------------------------------
# 2. Loop G message: has https:// link, no bare "/guild", names escaped
# ---------------------------------------------------------------------------

class _FakeConn:
    """Minimal context-manager DB connection for _run_guest_nudge_check."""

    def __init__(self, rows, *, snoozed_rows=None):
        self._rows = rows
        self._snoozed_rows = snoozed_rows or []
        self.updated_ids = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def cursor(self):
        return _FakeCursor(self)

    def commit(self):
        pass


class _FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self._result = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def execute(self, sql, params=None):
        if "SELECT id, name" in sql:
            self._result = list(self._conn._rows)
        elif "UPDATE guild.guest_requests SET last_nudged_at" in sql:
            self._conn.updated_ids = params[0] if params else None
            self._result = []

    def fetchall(self):
        return self._result


def _patch_loop_g(monkeypatch, rows, *, send_ok=True):
    """Patch externals so _run_guest_nudge_check can run. Returns the mock requests.post."""
    monkeypatch.setenv("BASE_URL", "https://minimoi.ai")

    conn = _FakeConn(rows)

    # Patch _db to return our fake connection
    import domains.cos.chief_of_staff as cos
    monkeypatch.setattr(cos, "_db", lambda: conn)

    # Patch is_production to True
    prod_mod = types.ModuleType("utils.role")
    prod_mod.is_production = lambda: True
    monkeypatch.setitem(__import__("sys").modules, "utils.role", prod_mod)

    # Patch telegram helpers
    tg_mod = types.ModuleType("utils.telegram")
    tg_mod.get_cos_token = lambda: "fake-token"
    tg_mod.get_chat_id = lambda: "123"
    monkeypatch.setitem(__import__("sys").modules, "utils.telegram", tg_mod)

    mock_post = MagicMock()
    if send_ok:
        mock_post.return_value.raise_for_status = MagicMock()
    else:
        mock_post.return_value.raise_for_status.side_effect = Exception("send failed")
    monkeypatch.setattr(cos.requests, "post", mock_post)

    return conn, mock_post


def test_message_has_https_link_no_bare_guild(monkeypatch):
    rows = [{"id": 1, "name": "Alice"}]
    conn, mock_post = _patch_loop_g(monkeypatch, rows)

    from domains.cos.chief_of_staff import _run_guest_nudge_check
    result = _run_guest_nudge_check()

    assert result["nudged"] == 1
    msg = mock_post.call_args[1]["json"]["text"]
    # Must contain an https:// link
    assert "https://minimoi.ai/guild/operate" in msg
    # Must NOT contain a bare /guild without https://
    lines = msg.split("\n")
    for line in lines:
        # Allow /guild only within a full URL
        if "/guild" in line:
            assert "https://" in line, f"bare /guild found in: {line}"


def test_names_are_html_escaped(monkeypatch):
    rows = [{"id": 1, "name": '<script>alert("xss")</script>'}]
    conn, mock_post = _patch_loop_g(monkeypatch, rows)

    from domains.cos.chief_of_staff import _run_guest_nudge_check
    _run_guest_nudge_check()

    msg = mock_post.call_args[1]["json"]["text"]
    assert "<script>" not in msg
    assert html.escape('<script>alert("xss")</script>') in msg


def test_last_nudged_at_unchanged_on_failed_send(monkeypatch):
    rows = [{"id": 1, "name": "Bob"}]
    conn, mock_post = _patch_loop_g(monkeypatch, rows, send_ok=False)

    from domains.cos.chief_of_staff import _run_guest_nudge_check
    result = _run_guest_nudge_check()

    # The UPDATE should not have been executed
    assert conn.updated_ids is None
    assert result["sent"] is False


def test_last_nudged_at_set_after_successful_send(monkeypatch):
    rows = [{"id": 1, "name": "Carol"}, {"id": 2, "name": "Dave"}]
    conn, mock_post = _patch_loop_g(monkeypatch, rows)

    from domains.cos.chief_of_staff import _run_guest_nudge_check
    result = _run_guest_nudge_check()

    assert result["sent"] is True
    assert conn.updated_ids == [1, 2]


# ---------------------------------------------------------------------------
# 3. Loop G query skips snoozed requests
# ---------------------------------------------------------------------------

def test_snoozed_request_skipped_by_query():
    """The SQL in Loop G filters out rows where snoozed_until >= NOW()."""
    # We verify the SQL text in the source contains the snooze condition.
    import domains.cos.chief_of_staff as cos
    import inspect
    source = inspect.getsource(cos._run_guest_nudge_check)
    assert "snoozed_until IS NULL OR snoozed_until < NOW()" in source


# ---------------------------------------------------------------------------
# 4. Build-queue nudge uses full URL
# ---------------------------------------------------------------------------

def test_build_discipline_message_has_full_url():
    import inspect
    import domains.cos.chief_of_staff as cos
    source = inspect.getsource(cos._run_build_discipline_check)
    assert "_portal_url" in source
    assert 'Review at /guild/build/queue' not in source


# ---------------------------------------------------------------------------
# 5. Snooze button on /guild/operate
# ---------------------------------------------------------------------------

def test_snooze_button_present_in_template():
    template_path = os.path.join(
        os.path.dirname(__file__), "..",
        "minimoi_portal", "templates", "guild", "operate.html"
    )
    with open(template_path) as f:
        content = f.read()
    assert "/snooze" in content
    assert "Snooze 7d" in content


# ---------------------------------------------------------------------------
# 6. Snooze route exists in app module
# ---------------------------------------------------------------------------

def test_snooze_route_exists():
    """The snooze POST route is registered."""
    import importlib
    import minimoi_portal.app as portal_app
    source_path = os.path.join(
        os.path.dirname(__file__), "..",
        "minimoi_portal", "app.py"
    )
    with open(source_path) as f:
        source = f.read()
    assert 'guest-requests/<int:req_id>/snooze' in source
    assert 'snoozed_until' in source


# ---------------------------------------------------------------------------
# 7. Migration file
# ---------------------------------------------------------------------------

def test_migration_file_exists():
    migration = os.path.join(
        os.path.dirname(__file__), "..",
        "domains", "guild", "db", "migrations",
        "011_guest_requests_snoozed_until.sql"
    )
    assert os.path.isfile(migration)
    with open(migration) as f:
        content = f.read()
    assert "snoozed_until" in content
    assert "TIMESTAMPTZ" in content
    assert "IF NOT EXISTS" in content
