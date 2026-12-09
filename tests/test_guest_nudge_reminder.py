"""Behaviour tests for Loop G — guest access staleness nudge.

The module-level DATABASE_URL guard in chief_of_staff.py fires at import time,
so we set a dummy DSN before any import of that module (issue #42).
No real connection is made — _db is always patched.
"""
import os

os.environ.setdefault("DATABASE_URL", "postgresql://test:test@localhost:5432/test")
# Ensure we never trigger real Telegram sends in tests.
os.environ.setdefault("MINIMOI_ROLE", "development")

from contextlib import contextmanager
from unittest.mock import MagicMock, patch


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_rows(rows):
    """Build a list of dicts mimicking psycopg2 RealDictRow results."""
    return [{"id": r[0], "name": r[1]} for r in rows]


@contextmanager
def _fake_db(rows, *, raise_on_update=None):
    """Context-manager replacement for ``_db`` that returns *rows* from the
    SELECT and optionally raises *raise_on_update* on the UPDATE.
    """
    cur = MagicMock()
    fetched = _make_rows(rows)
    cur.fetchall.return_value = fetched

    call_count = {"n": 0}

    def _execute(sql, params=None):
        call_count["n"] += 1
        if raise_on_update and call_count["n"] > 1:
            raise raise_on_update

    cur.execute = _execute

    conn = MagicMock()
    conn.cursor.return_value.__enter__ = lambda s: cur
    conn.cursor.return_value.__exit__ = lambda s, *a: None

    @contextmanager
    def db():
        yield conn

    yield db, cur


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestLoopGNudgesStaleRequests:
    """Loop G sends a Telegram nudge for every stale guest-access request."""

    def test_single_stale_request_nudged(self):
        rows = [(1, "Alice")]
        with _fake_db(rows) as (db, cur):
            with patch("domains.cos.chief_of_staff._db", db):
                from domains.cos.chief_of_staff import _run_guest_nudge_check
                result = _run_guest_nudge_check()

        assert result["nudged"] == 1

    def test_multiple_stale_requests_nudged(self):
        rows = [(1, "Alice"), (2, "Bob"), (3, "Carol")]
        with _fake_db(rows) as (db, cur):
            with patch("domains.cos.chief_of_staff._db", db):
                from domains.cos.chief_of_staff import _run_guest_nudge_check
                result = _run_guest_nudge_check()

        assert result["nudged"] == 3


class TestLoopGSkipsRecentlyNudged:
    """Loop G returns nudged=0 when no rows match the staleness query
    (i.e. all rows were nudged recently and the SQL WHERE filters them out).
    """

    def test_no_stale_rows_returns_zero(self):
        with _fake_db([]) as (db, cur):
            with patch("domains.cos.chief_of_staff._db", db):
                from domains.cos.chief_of_staff import _run_guest_nudge_check
                result = _run_guest_nudge_check()

        assert result == {"nudged": 0}


class TestLastNudgedAtOnlyAfterSuccessfulSend:
    """last_nudged_at UPDATE runs inside the same transaction as the SELECT.
    If the UPDATE raises, the error is caught and nudged=0 is returned — the
    timestamp is never persisted.
    """

    def test_update_failure_returns_error(self):
        rows = [(1, "Alice")]
        exc = RuntimeError("connection lost")
        with _fake_db(rows, raise_on_update=exc) as (db, cur):
            with patch("domains.cos.chief_of_staff._db", db):
                from domains.cos.chief_of_staff import _run_guest_nudge_check
                result = _run_guest_nudge_check()

        assert result["nudged"] == 0
        assert "connection lost" in result["error"]


class TestDbErrorGracefulDegradation:
    """When _db() itself raises, the function returns nudged=0 with an error."""

    def test_db_connection_error(self):
        @contextmanager
        def broken_db():
            raise RuntimeError("cannot connect")
            yield  # noqa: unreachable — needed for generator syntax

        with patch("domains.cos.chief_of_staff._db", broken_db):
            from domains.cos.chief_of_staff import _run_guest_nudge_check
            result = _run_guest_nudge_check()

        assert result["nudged"] == 0
        assert "cannot connect" in result["error"]
