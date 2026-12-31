"""A forwarded email reaches Master Craftsman as the owner's own message, once (mc_mail_in.py; issue 958)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "partner_mail"))
from core.partner_mail import message as M  # noqa: E402
from core.partner_mail.mailbox import NotNow, key_of  # noqa: E402
from minimoi_portal.guild_ui import mc_mail_in, mc_queue_send as mqs  # noqa: E402
from minimoi_portal.guild_ui.conversations import conversations_of  # noqa: E402
from minimoi_portal.guild_ui.mc.turn_ledger import Admission  # noqa: E402

from floor_helpers import load_portal  # noqa: E402,F401
from floor_db_helpers import floor_db, floored  # noqa: E402,F401
from mail_samples import OWNERS, mail  # noqa: E402
from test_mc_queue_send import held  # noqa: E402,F401
from test_mc_streaming import _fresh_dispatch_state  # noqa: E402,F401

KEY = key_of("partner@example.net", 7, 4)


@pytest.fixture
def chat(held, monkeypatch):  # noqa: F811
    """The stand-in queue answers a repeat as the real one does (TurnLedger._existing; proven in test_mc_queue_send_postgres.py)."""
    plain = held.q.enqueue

    def enqueue(**kw):
        for row in held.q.rows:
            if row["note_request_id"] == kw["note_request_id"]:
                return Admission({"queued": "queued", "claimed": "running"}.get(row["state"], "done"), entry=row, position=1)
        return plain(**kw)
    monkeypatch.setattr(held.q, "enqueue", enqueue)
    return mc_mail_in.Chat(app=held.app, mount=held.mount, services=held.services, principal=held.principal)


def _mail(**kw):
    return M.read(mail(**kw), OWNERS)


def _go(h):
    s = h.sender()
    s.run_once()
    h.clock.now += mqs.GRACE_S
    return s.run_once()


def test_he_answers_it_in_a_chat_of_its_own_with_no_page_open(held, chat):  # noqa: F811
    chat.take(_mail(files=[("role.txt", b"The role: director.", "text/plain"), ("x.bin", b"\x00\x01", "application/octet-stream")]), KEY)
    row, = held.q.rows
    kept = conversations_of(held.services).get(row["conversation_id"], held.principal)
    assert kept["title"] == "Email: Fwd: Interview" and [d["name"] for d in kept["documents"]] == ["forwarded email.txt", "role.txt"]
    assert _go(held) == "sending"
    sent = str(held.runtime.sent[-1])
    assert "Please file this." in sent and "Tuesday 12 January" in sent and "The role: director." in sent and "x.bin" in sent


def test_the_same_mail_again_changes_nothing_before_or_after_the_answer(held, chat):  # noqa: F811
    chat.take(_mail(), KEY)
    chat.take(_mail(), KEY)
    row, = held.q.rows
    calls = len(held.runtime.sent)
    _go(held)
    chat.take(_mail(), KEY)
    assert len(held.q.rows) == 1 and len(held.runtime.sent) == calls + 1
    assert len(conversations_of(held.services).get(row["conversation_id"], held.principal)["documents"]) == 1


def test_a_full_line_waits(held, chat, monkeypatch):  # noqa: F811
    from minimoi_portal.guild_ui.mc import ledger_gate

    def full(*a, **k):
        raise ledger_gate.Refusal("queue_full", "full", 409)
    monkeypatch.setattr(ledger_gate, "enqueue", full)
    with pytest.raises(NotNow):
        chat.take(_mail(), KEY)


def test_off_unless_named_and_never_without_the_sender(held):  # noqa: F811
    assert mc_mail_in.attach(held.app, "guild_ui_next", held.services) is None
    held.mount["feature_environ"] = {**held.mount["feature_environ"], "MINIMOI_MC_MAILBOX": "p@example.net", "MINIMOI_MC_MAIL_DIR": "/x"}
    assert held.mount.get("mc_queue_sender") is None and mc_mail_in.attach(held.app, "guild_ui_next", held.services) is None
