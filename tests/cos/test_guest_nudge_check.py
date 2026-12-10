"""Guest-access staleness nudge — DB-backed 24 h cooldown (issue #821).

Tests cover:
  - 24-hour expiry (nudged >24 h ago is eligible; <24 h is not)
  - shrinking set sends nothing
  - restart (fresh module load, same set nudged <24 h) sends nothing
  - retry after a failed send nudges again
  - NULL and markup build titles are escaped
  - failed send / non-production / success / exception / HTML escaping
  - full https links in messages
"""
import sys
from contextlib import contextmanager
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


# ── DB fake ──────────────────────────────────────────────────────────────────

def _fake_db(stale_rows):
    """Return a (context-manager factory, updates list) pair.

    The fake cursor returns *stale_rows* on the first SELECT and records
    UPDATE calls in the returned list so tests can assert on them.
    """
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


# ── Helpers ──────────────────────────────────────────────────────────────────

def _setup(monkeypatch, module, stale_rows, *, production=True):
    """Wire a fake DB and Telegram helpers into *module*."""
    db_ctx, updates = _fake_db(stale_rows)
    monkeypatch.setattr(module, "_db", db_ctx)
    monkeypatch.setattr("utils.role.is_production", lambda: production)
    if production:
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")
    return db_ctx, updates


# ── URL helper ───────────────────────────────────────────────────────────────

class TestGuildUrl:
    def test_uses_base_url_env(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        monkeypatch.setenv("BASE_URL", "https://dev.minimoi.ai")
        assert module._guild_url("/guild/operate") == "https://dev.minimoi.ai/guild/operate"

    def test_falls_back_to_production(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        monkeypatch.delenv("BASE_URL", raising=False)
        assert module._guild_url() == "https://minimoi.ai/guild/operate"

    def test_empty_base_url_falls_back(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        monkeypatch.setenv("BASE_URL", "")
        assert module._guild_url() == "https://minimoi.ai/guild/operate"


# ── Cooldown: DB-backed 24 h ────────────────────────────────────────────────

class TestCooldownAfterSend:
    def test_failed_send_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        _, updates = _setup(monkeypatch, module, stale)
        fake_resp = SimpleNamespace(ok=False, status_code=500)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated when send fails"

    def test_non_production_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        _, updates = _setup(monkeypatch, module, stale, production=False)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated in non-production"

    def test_successful_send_records_cooldown(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]
        _, updates = _setup(monkeypatch, module, stale)
        fake_resp = SimpleNamespace(ok=True, status_code=200)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 2
        assert len(updates) == 1, "last_nudged_at should be updated exactly once after successful send"
        assert "UPDATE" in updates[0][0]

    def test_send_exception_no_cooldown_update(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        _, updates = _setup(monkeypatch, module, stale)

        def raise_on_send(*a, **k):
            raise ConnectionError("network down")

        monkeypatch.setattr(module.requests, "post", raise_on_send)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0
        assert updates == [], "last_nudged_at must not be updated when send raises"


# ── 24-hour expiry (the SQL does the filtering) ─────────────────────────────

class TestTwentyFourHourExpiry:
    """The cooldown is enforced by the SQL WHERE clause using last_nudged_at.

    The fake DB simulates "already nudged <24 h ago" by returning an empty
    result set, and ">24 h ago" by returning rows.
    """

    def test_nudged_over_24h_ago_is_eligible(self, monkeypatch, tmp_path):
        """DB returns rows when last_nudged_at > 24 h → nudge fires."""
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        _setup(monkeypatch, module, stale)
        fake_resp = SimpleNamespace(ok=True, status_code=200)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 1

    def test_nudged_under_24h_is_not_eligible(self, monkeypatch, tmp_path):
        """DB returns no rows when last_nudged_at < 24 h → nothing to nudge."""
        module = _load_module(monkeypatch, tmp_path)
        _setup(monkeypatch, module, [])  # empty = all within cooldown

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0


# ── Shrinking set ────────────────────────────────────────────────────────────

class TestShrinkingSet:
    def test_shrinking_set_sends_nothing(self, monkeypatch, tmp_path):
        """With A and B pending, granting A must not trigger a nudge for B
        within 24 h, because B was already nudged and its last_nudged_at
        is recent. The DB returns nothing because B's cooldown is active."""
        module = _load_module(monkeypatch, tmp_path)
        # Simulate: after granting A, only B remains but B was nudged <24h ago
        # → DB returns empty (B's last_nudged_at is recent)
        _setup(monkeypatch, module, [])

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0


# ── Restart resilience ───────────────────────────────────────────────────────

class TestRestartResilience:
    def test_fresh_load_same_set_already_nudged(self, monkeypatch, tmp_path):
        """A restart (fresh module load) with the same set already nudged
        <24 h ago sends nothing, because the cooldown lives in the DB."""
        module = _load_module(monkeypatch, tmp_path)
        # DB returns nothing because all requests were nudged <24 h ago
        _setup(monkeypatch, module, [])

        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0


# ── Retry after failed send ─────────────────────────────────────────────────

class TestRetryAfterFailedSend:
    def test_retry_after_failed_send_nudges_again(self, monkeypatch, tmp_path):
        """A failed send does not update last_nudged_at, so the next check
        picks up the same rows and tries again."""
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]

        # First attempt: fails
        _, updates1 = _setup(monkeypatch, module, stale)
        fake_fail = SimpleNamespace(ok=False, status_code=500)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_fail)
        r1 = module._run_guest_nudge_check()
        assert r1["nudged"] == 0
        assert updates1 == []

        # Second attempt: succeeds (same rows because last_nudged_at untouched)
        _, updates2 = _setup(monkeypatch, module, stale)
        fake_ok = SimpleNamespace(ok=True, status_code=200)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_ok)
        r2 = module._run_guest_nudge_check()
        assert r2["nudged"] == 1
        assert len(updates2) == 1


# ── HTML escaping ────────────────────────────────────────────────────────────

class TestHtmlEscaping:
    def test_guest_name_markup_is_escaped(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": '<script>alert("xss")</script>'}]
        _setup(monkeypatch, module, stale)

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


# ── Message contains full URL ────────────────────────────────────────────────

class TestMessageUrl:
    def test_message_contains_full_url_not_bare_guild(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)
        monkeypatch.setenv("BASE_URL", "https://minimoi.ai")
        stale = [{"id": 1, "name": "Alice"}]
        _setup(monkeypatch, module, stale)

        sent_messages = []

        def capture_post(url, json=None, **kw):
            sent_messages.append(json["text"])
            return SimpleNamespace(ok=True, status_code=200)

        monkeypatch.setattr(module.requests, "post", capture_post)

        module._run_guest_nudge_check()
        assert len(sent_messages) == 1
        text = sent_messages[0]
        assert "https://minimoi.ai/guild/operate" in text
        assert '"/guild"' not in text
        assert ">/guild<" not in text


# ── Build discipline: NULL / markup titles ───────────────────────────────────

class TestBuildDisciplineTitles:
    def test_null_title_does_not_raise(self, monkeypatch, tmp_path):
        """html.escape(None) would raise; str(t or '(untitled)') prevents it."""
        module = _load_module(monkeypatch, tmp_path)

        class FakeCursor:
            def execute(self, sql, params=None):
                if "SELECT" in sql:
                    self._rows = [(1, None, "spec_ready", "2026-01-01")]
                elif "UPDATE" in sql or "INSERT" in sql:
                    pass

            def fetchall(self):
                return self._rows

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

            def close(self):
                pass

        sent_messages = []
        monkeypatch.setattr(module, "_db", lambda: FakeConn())
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        def capture(url, json=None, **kw):
            sent_messages.append(json["text"])
            return SimpleNamespace(ok=True, status_code=200)

        monkeypatch.setattr(module.requests, "post", capture)

        result = module._run_build_discipline_check()
        # The function must not raise, and the message must contain (untitled)
        assert len(result["flagged"]) == 1
        assert len(sent_messages) == 1
        assert "(untitled)" in sent_messages[0]

    def test_markup_title_is_escaped(self, monkeypatch, tmp_path):
        """Titles with HTML markup are escaped in the message."""
        module = _load_module(monkeypatch, tmp_path)

        from contextlib import contextmanager

        sent_messages = []

        class FakeCursor:
            def execute(self, sql, params=None):
                if "SELECT" in sql:
                    self._rows = [(1, "<b>evil</b>", "spec_ready", "2026-01-01")]
                elif "UPDATE" in sql or "INSERT" in sql:
                    pass

            def fetchall(self):
                return self._rows

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        class FakeConn:
            def cursor(self):
                return FakeCursor()

            def commit(self):
                pass

            def close(self):
                pass

        monkeypatch.setattr(module, "_db", lambda: FakeConn())
        monkeypatch.setattr("utils.role.is_production", lambda: True)
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "tok")
        monkeypatch.setattr("utils.telegram.get_chat_id", lambda: "123")

        def capture(url, json=None, **kw):
            sent_messages.append(json["text"])
            return SimpleNamespace(ok=True, status_code=200)

        monkeypatch.setattr(module.requests, "post", capture)

        module._run_build_discipline_check()
        assert len(sent_messages) == 1
        assert "<b>evil</b>" not in sent_messages[0]
        assert "&lt;b&gt;evil&lt;/b&gt;" in sent_messages[0]


# ── SELECT cooldown filter ────────────────────────────────────────────────────

class TestSelectCooldownFilter:
    """The SELECT in _run_guest_nudge_check must filter on the 24 h cooldown."""

    def test_select_filters_on_last_nudged_at(self, monkeypatch, tmp_path):
        """Assert the SQL includes the last_nudged_at IS NULL / 24-hour clause."""
        import re

        module = _load_module(monkeypatch, tmp_path)

        executed_sqls = []

        class CaptureCursor:
            def execute(self, sql, params=None):
                executed_sqls.append(sql)
                if "SELECT" in sql:
                    self._rows = []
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
                return CaptureCursor()

            def commit(self):
                pass

        @contextmanager
        def db_ctx():
            yield FakeConn()

        monkeypatch.setattr(module, "_db", db_ctx)

        module._run_guest_nudge_check()

        select_sqls = [s for s in executed_sqls if "SELECT" in s]
        assert select_sqls, "expected at least one SELECT"
        sql_normalised = " ".join(select_sqls[0].split())
        assert "last_nudged_at IS NULL" in sql_normalised, \
            "SELECT must include last_nudged_at IS NULL"
        assert re.search(
            r"last_nudged_at\s*<\s*NOW\(\)\s*-\s*INTERVAL\s+'24 hours'",
            sql_normalised,
        ), "SELECT must include last_nudged_at < NOW() - INTERVAL '24 hours'"


# ── Failed-send logging safety ───────────────────────────────────────────────

class TestFailedSendLogging:
    def test_failed_send_logs_status_not_url(self, monkeypatch, tmp_path):
        """A failed Telegram send must log the status code but never the URL
        (which contains the bot token)."""
        module = _load_module(monkeypatch, tmp_path)
        stale = [{"id": 1, "name": "Alice"}]
        _setup(monkeypatch, module, stale)

        fake_resp = SimpleNamespace(ok=False, status_code=403)
        monkeypatch.setattr(module.requests, "post", lambda *a, **k: fake_resp)

        log_messages = []
        monkeypatch.setattr(module.log, "warning",
                            lambda fmt, *args: log_messages.append(fmt % args))

        module._run_guest_nudge_check()

        assert any("403" in m for m in log_messages), "status code should be logged"
        assert not any("bot" in m.lower() and "tok" in m for m in log_messages), \
            "bot token must not appear in log"

    def test_send_exception_never_logs_the_token(self, monkeypatch, tmp_path):
        """requests puts the URL, /bot<token>/sendMessage, in its error text: only the error type is logged."""
        module = _load_module(monkeypatch, tmp_path)
        _setup(monkeypatch, module, [{"id": 1, "name": "Alice"}])
        monkeypatch.setattr("utils.telegram.get_cos_token", lambda: "SECRET123")

        def raise_with_url(url, *a, **k):
            raise ConnectionError(f"Max retries exceeded with url: {url}")

        monkeypatch.setattr(module.requests, "post", raise_with_url)
        logged = []
        monkeypatch.setattr(module.log, "error", lambda fmt, *args: logged.append(fmt % args))

        assert module._run_guest_nudge_check()["nudged"] == 0
        assert logged == ["guest_nudge_check: send error: ConnectionError"]
        assert not any("SECRET123" in m for m in logged)


# ── Snooze (#821, migration 011) ────────────────────────────────────────────

class TestSnooze:
    """A snoozed request is skipped by the SELECT; before migration 011 the reminder runs without the filter."""

    @staticmethod
    def _capture_db(stale_rows, *, missing_column=False):
        executed, rollbacks = [], []

        class MissingColumn(Exception):
            pgcode = "42703"

        class Cursor:
            _rows = []

            def execute(self, sql, params=None):
                executed.append(sql)
                if "SELECT" in sql:
                    if missing_column and "snoozed_until" in sql:
                        raise MissingColumn("column snoozed_until does not exist")
                    self._rows = list(stale_rows)

            def fetchall(self):
                return self._rows

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        class Conn:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def cursor(self):
                return Cursor()

            def rollback(self):
                rollbacks.append(True)

        @contextmanager
        def db_ctx():
            yield Conn()

        return db_ctx, executed, rollbacks

    def _run(self, monkeypatch, tmp_path, *, missing_column=False, error=None):
        module = _load_module(monkeypatch, tmp_path)
        db, executed, rollbacks = self._capture_db([{"id": 1, "name": "Alice"}], missing_column=missing_column)
        monkeypatch.setattr(module, "_db", db)
        monkeypatch.setattr("utils.role.is_production", lambda: False)
        return module, module._run_guest_nudge_check(), executed, rollbacks

    def test_select_skips_snoozed_requests(self, monkeypatch, tmp_path):
        _, _, executed, rollbacks = self._run(monkeypatch, tmp_path)
        selects = [" ".join(s.split()) for s in executed if "SELECT" in s]
        assert len(selects) == 1
        assert "AND (snoozed_until IS NULL OR snoozed_until <= NOW())" in selects[0]
        assert "last_nudged_at < NOW() - INTERVAL '24 hours'" in selects[0], "the 24 h cooldown stays"
        assert rollbacks == []

    def test_before_migration_runs_without_the_snooze_filter(self, monkeypatch, tmp_path):
        module, result, executed, rollbacks = self._run(monkeypatch, tmp_path, missing_column=True)
        selects = [s for s in executed if "SELECT" in s]
        assert len(selects) == 2 and "snoozed_until" in selects[0] and "snoozed_until" not in selects[1]
        assert rollbacks == [True], "the failed statement is rolled back before the retry"
        assert "error" not in result

    def test_other_errors_are_reported_not_retried(self, monkeypatch, tmp_path):
        module = _load_module(monkeypatch, tmp_path)

        class Boom(Exception):
            pgcode = "08006"   # connection failure

        @contextmanager
        def db():
            class Conn:
                def cursor(self):
                    class C:
                        def execute(self, sql, params=None):
                            raise Boom("connection lost")

                        def __enter__(self):
                            return self

                        def __exit__(self, *a):
                            pass
                    return C()

                def rollback(self):
                    raise AssertionError("must not retry on other errors")
            yield Conn()

        monkeypatch.setattr(module, "_db", db)
        result = module._run_guest_nudge_check()
        assert result["nudged"] == 0 and "connection lost" in result["error"]
