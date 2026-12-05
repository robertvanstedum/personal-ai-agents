"""Chief of Staff's phone push call (#787): once per saved reply, never the owner's words or a stream note, never
blocking or failing the reply, and nothing at all without its environment. No network: the HTTP call is replaced."""
from __future__ import annotations

import json
import logging
import os
import threading

import pytest

from domains.cos import push_raise
from domains.cos.history import History, HistoryRefused

TOKEN = "p" * 48


class Clock:
    def __init__(self):
        self.minute = 0

    def __call__(self):
        self.minute += 1
        return f"2026-12-04T09:{self.minute:02d}:00+00:00"


@pytest.fixture
def hist(tmp_path):
    folder = tmp_path / "conversations"
    folder.mkdir()
    return History(folder, "dev", clock=Clock())


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "push-raise-token"
    path.write_text(TOKEN + "\n")
    os.chmod(path, 0o600)
    return path


@pytest.fixture
def calls(monkeypatch, token_file):
    """Push env on; every raise recorded synchronously (the thread is joined)."""
    seen, done = [], threading.Event()
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_URL", "http://portal:5001")
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_TOKEN_FILE", str(token_file))
    monkeypatch.setattr(push_raise, "_state", {"warned": False})

    def post(url, token, body):
        seen.append((url, token, json.loads(body)))
        done.set()
        return 200
    monkeypatch.setattr(push_raise, "_post", post)
    real = push_raise.reply_saved
    monkeypatch.setattr(push_raise, "reply_saved", lambda *a, **k: real(*a, wait=True, **k))
    return seen


def send(cid, tid="t-0a1b2c3d4e5f6a", text="Plan my week"):
    return {"schema": "minimoi.cos.send/1", "conversation_id": cid, "turn_id": tid, "text": text, "channel": "web"}


def test_a_saved_reply_raises_once_with_ids_only(hist, calls):
    cid = hist.ensure_default()["conversation_id"]
    hist.begin(send(cid))
    assert calls == []                                                     # the owner's own words never push
    hist.answer(cid, "t-0a1b2c3d4e5f6a", "Here is your week: the secret plan.")
    assert calls == [("http://portal:5001/internal/push/v1/raise", TOKEN,
                      {"partner": "chief_of_staff", "conversation_id": cid, "message_id": "t-0a1b2c3d4e5f6a"})]
    hist.answer(cid, "t-0a1b2c3d4e5f6a", "Here is your week: the secret plan.")   # an idempotent repeat
    assert len(calls) == 1
    assert "secret plan" not in json.dumps(calls)


def test_a_stream_note_does_not_raise(hist, calls):
    cid = hist.ensure_default()["conversation_id"]
    hist.add_note({"schema": "minimoi.cos.stream_note/1", "note_id": "nudge:push-test-1", "conversation_id": cid,
                   "kind": "nudge", "created_at": "2026-12-04T09:00:00+00:00", "text": "A nudge"})
    assert calls == []


def test_nothing_is_sent_without_the_environment(hist, monkeypatch):
    monkeypatch.delenv("MINIMOI_PUSH_RAISE_URL", raising=False)
    monkeypatch.delenv("MINIMOI_PUSH_RAISE_TOKEN_FILE", raising=False)
    sent = []
    monkeypatch.setattr(push_raise, "_post", lambda *a: sent.append(a) or 200)
    started = []
    real = push_raise.reply_saved
    monkeypatch.setattr(push_raise, "reply_saved", lambda *a, **k: started.append(real(*a, **k)))
    cid = hist.ensure_default()["conversation_id"]
    hist.begin(send(cid))
    assert hist.answer(cid, "t-0a1b2c3d4e5f6a", "Fine.")["status"] == "answered"
    assert started == [None] and sent == []                                # called, and no thread was started
    assert real("c", "t", environ={"MINIMOI_PUSH_RAISE_URL": "http://portal:5001"}) is None
    assert real("c", "t", environ={"MINIMOI_PUSH_RAISE_TOKEN_FILE": "/x"}) is None


def test_a_failing_portal_never_fails_the_reply_and_is_logged_once(hist, monkeypatch, token_file, caplog):
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_URL", "http://portal:5001")
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_TOKEN_FILE", str(token_file))
    monkeypatch.setattr(push_raise, "_state", {"warned": False})

    def down(url, token, body):
        raise ConnectionRefusedError("portal down")
    monkeypatch.setattr(push_raise, "_post", down)
    real = push_raise.reply_saved
    monkeypatch.setattr(push_raise, "reply_saved", lambda *a, **k: real(*a, wait=True, **k))
    cid = hist.ensure_default()["conversation_id"]
    with caplog.at_level(logging.WARNING, logger="cos.push"):
        for n in range(3):
            tid = f"t-0a1b2c3d4e5f{n:02d}"
            hist.begin(send(cid, tid=tid))
            assert hist.answer(cid, tid, "Reply")["status"] == "answered"
    assert caplog.text.count("cos push: raise failed") == 1
    assert "portal down" not in caplog.text


def test_the_reply_does_not_wait_on_a_slow_portal(hist, monkeypatch, token_file):
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_URL", "http://portal:5001")
    monkeypatch.setenv("MINIMOI_PUSH_RAISE_TOKEN_FILE", str(token_file))
    gate = threading.Event()
    monkeypatch.setattr(push_raise, "_post", lambda *a: gate.wait(5) and 200)
    cid = hist.ensure_default()["conversation_id"]
    hist.begin(send(cid))
    assert hist.answer(cid, "t-0a1b2c3d4e5f6a", "Reply")["status"] == "answered"       # returned while the call waits
    gate.set()


def test_a_token_file_others_can_read_is_not_used(tmp_path, monkeypatch, caplog):
    loose = tmp_path / "loose"
    loose.write_text(TOKEN)
    os.chmod(loose, 0o644)
    sent = []
    monkeypatch.setattr(push_raise, "_state", {"warned": False})
    with caplog.at_level(logging.WARNING, logger="cos.push"):
        push_raise.reply_saved("cosc-0123456789ab", "t-1", environ={
            "MINIMOI_PUSH_RAISE_URL": "http://portal:5001", "MINIMOI_PUSH_RAISE_TOKEN_FILE": str(loose)},
            post=lambda *a: sent.append(a) or 200, wait=True)
    assert sent == [] and "token_file_unusable" in caplog.text


def test_an_owner_stop_refusal_is_unchanged(hist, calls):
    cid = hist.ensure_default()["conversation_id"]
    hist.begin(send(cid))
    hist.stop(cid, "t-0a1b2c3d4e5f6a", lambda: None)
    with pytest.raises(HistoryRefused):
        hist.answer(cid, "t-0a1b2c3d4e5f6a", "late")
    assert calls == []
