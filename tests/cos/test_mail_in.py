"""A forwarded email reaches Chief of Staff as the owner's own message, once (domains/cos/mail_in.py; issue 958)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "partner_mail"))
from core.partner_mail import message as M  # noqa: E402
from core.partner_mail.mailbox import NotNow, key_of  # noqa: E402
from domains.cos import mail_in, queue_send  # noqa: E402
from mail_samples import OWNERS, mail  # noqa: E402
from tests.cos.test_queue_send import ME, _go, h  # noqa: E402,F401

KEY = key_of("partner@example.net", 7, 4)


@pytest.fixture
def chat(h):  # noqa: F811
    return mail_in.Chat(h.hist, lambda: h.cos._cos_files, ME, h.folder.parent / "mail")


def _mail(**kw):
    return M.read(mail(**kw), OWNERS)


def test_she_answers_it_in_a_chat_of_its_own_with_no_page_open(h, chat):  # noqa: F811
    chat.take(_mail(files=[("role.txt", b"The role: director.", "text/plain"), ("x.bin", b"\x00\x01", "application/octet-stream")]), KEY)
    held = h.hist.queue(ME)
    assert len(held) == 1 and [f["name"] for f in held[0]["attachments"]][:2] == ["forwarded email.txt", "role.txt"]
    assert _go(h, h.sender()) == "sending"
    cid = held[0]["conversation_id"]
    assert h.hist.conversation(cid)["title"] == "Email: Fwd: Interview" and cid != h.cid
    turn, = h.hist.turns(cid)["items"]
    assert turn["status"] == "answered" and 'My note with it: "Please file this."' in turn["user_text"]
    sent = str(h.cos._test_sent[-1])
    assert "Tuesday 12 January" in sent and "The role: director." in sent
    assert h.cos._test_notes == []


def test_the_same_mail_again_changes_nothing_before_or_after_the_answer(h, chat):  # noqa: F811
    chat.take(_mail(), KEY)
    chat.take(_mail(), KEY)
    assert len(h.hist.queue(ME)) == 1
    _go(h, h.sender())
    chat.take(_mail(), KEY)
    assert h.hist.queue(ME) == [] and len(h.cos._test_sent) == 1


def test_a_full_line_waits(h, chat, monkeypatch):  # noqa: F811
    from domains.cos import history
    monkeypatch.setattr(history, "QUEUE_MAX", 0)
    with pytest.raises(NotNow):
        chat.take(_mail(), KEY)


def test_off_unless_named_and_never_without_the_sender(h, tmp_path):  # noqa: F811
    assert mail_in.start({}, h.hist, lambda: None, tmp_path) is None
    assert mail_in.start({"COS_MAILBOX": "p@example.net", queue_send.OWNER: ME}, h.hist, lambda: None, tmp_path) is None
