"""Blockers 1 & 2 on the guest-access staleness nudge (issue #821, PR #870).

Blocker 1 — cooldown is only recorded after the Telegram send succeeds:
  * a failed send leaves last_nudged_at untouched
  * a non-production run leaves last_nudged_at untouched
  * a successful send updates last_nudged_at

Blocker 2 — guest names are HTML-escaped in the message.
"""
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest


def _load_module(monkeypatch, tmp_path):
    """Import chief_of_staff with the scheduler and network stubbed."""
    for name in ("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.background",
                 "apscheduler.triggers", "apscheduler.triggers.cron", "apscheduler.triggers.interval"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")
    monkeypatch.setenv("DISABLE_TELEGRAM_POLL", "1")
    monkeypatch.setenv("COS_BACKEND_TYPE", "grok")
    monkeypatch.setenv("MINIMOI_LIMITS_DIR", str(tmp_path / "limits"))
    monkeypatch.setenv("COS_REMINDERS_DIR", str(tmp_path / "reminders"))
    (tmp_path / "conversations").mkdir(exist_ok=True)
    monkeypatch.setenv("COS_CONVERSATIONS_DIR", str(tmp_path / "conversations"))
    for name in ("COS_FILES_INBOX", "COS_FILES_OUTBOX", "MINIMOI_COS_MANAGED_REALTIME",
                 "COS_STORE_DIR", "COS_STORE_TOKEN_FILE", "COS_STORE_ENVIRONMENT"):
        monkeypatch.delenv(name, raising=False)
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module
    return module


# ── helpers ──────────────────────────────────────────────────────────────────

def _fake_db(stale_rows):
    """Return a context manager that yields a fake connection whose cursor
    returns *stale_rows* on the first SELECT and records UPDATE calls."""
    updates = []

    class FakeCursor:
        def __init__(self):
            self._first_select = True

        def execute(self, sql, params=None):
            if "SELECT" in sql and self._first_select:
                self._first_select = False
                self._rows = list(stale_rows)
            elif "UPDATE" in sql:
                updates.append((sql, params))
            else:
                self._rows = []

        def fetchall(self):
            return self._rows

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    class FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def cursor(self):
            return FakeCursor()

        def commit(self):
            pass

    @contextmanager
    def db_ctx():
        yield FakeConn()

    return db_ctx, updates


# ── Blocker 1: cooldown after successful send only ──────────────────────────

class TestCooldownAfterSend:
    def test_failed_send_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        db_ctx, updates = _fake_db(stale)

        monkeypatch.setattr(module, "_db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        # Simulate a failed HTTP response
        fake_resp = SimpleNamespace(ok=False, status_code=500)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated when send fails"

    def test_non_production_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        db_ctx, updates = _fake_db(stale)

        monkeypatch.setattr(module, "_db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: False)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated in non-production"

    def test_successful_send_records_cooldown(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]
        db_ctx, updates = _fake_db(stale)

        monkeypatch.setattr(module, "_db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        fake_resp = SimpleNamespace(ok=True, status_code=200)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 2
        assert len(updates) == 1, "last_nudged_at should be updated exactly once after successful send"
        assert "UPDATE" in updates[0][0]

    def test_send_exception_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        db_ctx, updates = _fake_db(stale)

        monkeypatch.setattr(module, "_db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        def raise_on_send(*a, **k):
            raise ConnectionError("network down")

        monkeypatch.setattr(module.requests, "post", raise_on_send)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated when send raises"


# ── Blocker 2: HTML escaping ────────────────────────────────────────────────

class TestHtmlEscaping:
    def test_guest_name_markup_is_escaped(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": '<script>alert("xss")</script>'}]
        db_ctx, _ = _fake_db(stale)

        monkeypatch.setattr(module, "_db", db_ctx)
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        sent_messages = []

        def capture_post(url, json=None, **kw):
            sent_messages.append(json["text"])
            return SimpleNamespace(ok=True, status_code=200)

        monkeypatch.setattr(module.requests, "post", capture_post)

        module._run_guest_nudge_check()
        assert len(sent_messages) == 1
        msg = sent_messages[0]
        assert "<script>" not in msg
        assert "&lt;script&gt;" in msg
