"""Hotfix #821: guest-access nudge sends a full URL (not bare /guild) and
uses a DB-backed 24 h cooldown instead of in-memory state.

Uses _load_module() to avoid import-time side-effects (Telegram poller,
scheduler start, DATABASE_URL leak).
"""
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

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
    monkeypatch.delenv("BASE_URL", raising=False)
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module
    return module


# ── helpers ──────────────────────────────────────────────────────────────────

def _fake_db_ctx(rows):
    """Return a context-manager factory whose cursor returns *rows*."""
    from contextlib import contextmanager

    class FakeCursor:
        def execute(self, sql, params=None):
            if "SELECT" in sql:
                self._rows = list(rows)
            else:
                pass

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

    return db_ctx


# ── URL tests ────────────────────────────────────────────────────────────────

def test_guild_url_uses_base_url_env(monkeypatch, tmp_path):
    cos = _load_module(monkeypatch, tmp_path)
    monkeypatch.setenv("BASE_URL", "https://dev.minimoi.ai")
    assert cos._guild_url("/guild/operate") == "https://dev.minimoi.ai/guild/operate"


def test_guild_url_falls_back_to_production(monkeypatch, tmp_path):
    cos = _load_module(monkeypatch, tmp_path)
    monkeypatch.delenv("BASE_URL", raising=False)
    assert cos._guild_url() == "https://minimoi.ai/guild/operate"


# ── nudge fires / DB-backed cooldown ────────────────────────────────────────

STALE_ROWS = [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]


def test_first_nudge_fires(monkeypatch, tmp_path):
    cos = _load_module(monkeypatch, tmp_path)
    monkeypatch.setattr(cos, "_db", _fake_db_ctx(STALE_ROWS))
    monkeypatch.setattr("utils.role.is_production", lambda: True)
    monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
    monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")
    monkeypatch.setattr(cos.requests, "post",
                        lambda *a, **k: SimpleNamespace(ok=True, status_code=200))

    result = cos._run_guest_nudge_check()
    assert result["nudged"] == 2


def test_no_stale_returns_zero(monkeypatch, tmp_path):
    """When DB returns no rows (all within cooldown), nothing is nudged."""
    cos = _load_module(monkeypatch, tmp_path)
    monkeypatch.setattr(cos, "_db", _fake_db_ctx([]))
    result = cos._run_guest_nudge_check()
    assert result["nudged"] == 0


# ── message text test ────────────────────────────────────────────────────────

def test_message_contains_full_url_not_bare_guild(monkeypatch, tmp_path):
    cos = _load_module(monkeypatch, tmp_path)
    monkeypatch.setenv("BASE_URL", "https://minimoi.ai")
    monkeypatch.setattr(cos, "_db", _fake_db_ctx([{"id": 1, "name": "Alice"}]))
    monkeypatch.setattr("utils.role.is_production", lambda: True)
    monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
    monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

    sent_messages = []

    def capture_post(url, json=None, **kw):
        sent_messages.append(json["text"])
        return SimpleNamespace(ok=True, status_code=200)

    monkeypatch.setattr(cos.requests, "post", capture_post)

    cos._run_guest_nudge_check()

    assert len(sent_messages) == 1
    text = sent_messages[0]
    assert "https://minimoi.ai/guild/operate" in text
    assert '"/guild"' not in text
    assert ">/guild<" not in text
