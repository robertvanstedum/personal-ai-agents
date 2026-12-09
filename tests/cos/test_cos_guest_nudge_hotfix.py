"""Hotfix #821: guest-access nudge sends a full URL (not bare /guild) and
does not repeat every six hours for the same set of pending requests."""
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# chief_of_staff.py refuses to import without DATABASE_URL
os.environ.setdefault("DATABASE_URL", "postgresql://test-only@127.0.0.1:1/none")

import domains.cos.chief_of_staff as cos  # noqa: E402


# ── helpers ──────────────────────────────────────────────────────────────────

def _reset_nudge_state():
    """Clear the in-memory dedup state between tests."""
    cos._guest_nudge_last_ids = frozenset()
    cos._guest_nudge_last_time = 0.0


def _fake_cursor(rows):
    cur = MagicMock()
    cur.fetchall.return_value = rows
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)
    return cur


def _fake_conn(rows):
    conn = MagicMock()
    conn.cursor.return_value = _fake_cursor(rows)
    conn.__enter__ = lambda s: s
    conn.__exit__ = MagicMock(return_value=False)
    return conn


# ── URL tests ────────────────────────────────────────────────────────────────

def test_guild_url_uses_base_url_env(monkeypatch):
    monkeypatch.setenv("BASE_URL", "https://dev.minimoi.ai")
    assert cos._guild_url("/guild/operate") == "https://dev.minimoi.ai/guild/operate"


def test_guild_url_falls_back_to_production(monkeypatch):
    monkeypatch.delenv("BASE_URL", raising=False)
    assert cos._guild_url() == "https://minimoi.ai/guild/operate"


# ── dedup / cooldown tests ───────────────────────────────────────────────────

STALE_ROWS = [{"id": 1, "name": "Alice"}, {"id": 2, "name": "Bob"}]


@patch("utils.role.is_production", return_value=True)
@patch("utils.telegram.get_cos_token", return_value="tok")
@patch("utils.telegram.get_chat_id", return_value="123")
@patch("domains.cos.chief_of_staff.requests.post")
@patch.object(cos, "_db")
def test_first_nudge_fires(mock_db, mock_post, _chat, _tok, _mock_prod):
    _reset_nudge_state()
    mock_db.return_value = _fake_conn(STALE_ROWS)
    mock_post.return_value = SimpleNamespace(ok=True, status_code=200)
    result = cos._run_guest_nudge_check()
    assert result["nudged"] == 2


@patch("utils.role.is_production", return_value=True)
@patch("utils.telegram.get_cos_token", return_value="tok")
@patch("utils.telegram.get_chat_id", return_value="123")
@patch("domains.cos.chief_of_staff.requests.post")
@patch.object(cos, "_db")
def test_same_set_is_suppressed(mock_db, mock_post, _chat, _tok, _mock_prod):
    _reset_nudge_state()
    mock_db.return_value = _fake_conn(STALE_ROWS)
    mock_post.return_value = SimpleNamespace(ok=True, status_code=200)
    cos._run_guest_nudge_check()                     # first call fires

    mock_db.return_value = _fake_conn(STALE_ROWS)
    result = cos._run_guest_nudge_check()            # same set → suppressed
    assert result["nudged"] == 0
    assert result.get("cooldown") is True


@patch("utils.role.is_production", return_value=True)
@patch("utils.telegram.get_cos_token", return_value="tok")
@patch("utils.telegram.get_chat_id", return_value="123")
@patch("domains.cos.chief_of_staff.requests.post")
@patch.object(cos, "_db")
def test_new_request_resets_cooldown(mock_db, mock_post, _chat, _tok, _mock_prod):
    _reset_nudge_state()
    mock_db.return_value = _fake_conn(STALE_ROWS)
    mock_post.return_value = SimpleNamespace(ok=True, status_code=200)
    cos._run_guest_nudge_check()                     # first call

    new_rows = STALE_ROWS + [{"id": 3, "name": "Charlie"}]
    mock_db.return_value = _fake_conn(new_rows)
    mock_post.return_value = SimpleNamespace(ok=True, status_code=200)
    result = cos._run_guest_nudge_check()            # new id → fires again
    assert result["nudged"] == 3


# ── message text test ────────────────────────────────────────────────────────

@patch("utils.telegram.get_cos_token", return_value="tok")
@patch("utils.telegram.get_chat_id", return_value="123")
@patch("utils.role.is_production", return_value=True)
@patch("domains.cos.chief_of_staff.requests.post")
@patch.object(cos, "_db")
def test_message_contains_full_url_not_bare_guild(
    mock_db, mock_post, _prod, _chat, _tok, monkeypatch,
):
    _reset_nudge_state()
    monkeypatch.setenv("BASE_URL", "https://minimoi.ai")
    mock_db.return_value = _fake_conn([{"id": 1, "name": "Alice"}])
    mock_post.return_value = SimpleNamespace(ok=True, status_code=200)

    cos._run_guest_nudge_check()

    assert mock_post.called
    call_kwargs = mock_post.call_args
    text = call_kwargs[1]["json"]["text"] if call_kwargs[1] else call_kwargs[0][1]["text"]
    assert "https://minimoi.ai/guild/operate" in text
    # Must not contain bare /guild that Telegram renders as bot command
    assert '"/guild"' not in text
    assert ">/guild<" not in text
