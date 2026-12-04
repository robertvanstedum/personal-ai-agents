"""#756: "Send a handoff to Claude Code" after pasting the hand-off carries that pasted text with the request. Only the owner's words choose
it, only a pasted text kept in this conversation within the last hour, the newest one; anything else sends his words alone, as before."""
from __future__ import annotations

import os
import time
from datetime import datetime, timezone

import pytest

from core import agent_requests as ar
from minimoi_portal.guild_ui.agent_ask import AskService, pick_handoff
from minimoi_portal.guild_ui.mc_tools_wiring import agent_asker

CONV = "c-30706b35073b"
NOW = time.time()
HANDOFF = "# Hand-off, 4 Dec 2026\n\nClaude Code: #784 Part A, #778, #780.\n" + "Detail.\n" * 1500


def iso(seconds_ago):
    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).isoformat().replace("+00:00", "Z")


def doc(i, name, ago, **kw):
    return {"id": f"d-{i:016x}", "name": name, "added_at": iso(ago), **kw}


DOCS = [doc(1, "pasted-text-20261204T160000Z.txt", 3000), doc(2, "pasted-text-20261204T173404Z.txt", 120), doc(3, "release-notes.md", 60)]


@pytest.mark.parametrize("words", ["Send a handoff to claude code", "Send the hand-off to Codex", "Pass the pasted text to Claude Code",
                                   "Give Claude Code the attached handover"])
def test_his_words_about_a_hand_off_take_the_newest_paste_of_the_last_hour(words):
    assert pick_handoff(words, DOCS, now=NOW)["name"] == "pasted-text-20261204T173404Z.txt"     # never the uploaded file, never the older paste


@pytest.mark.parametrize("words", ["Ask Claude Code to check the voice menu", "Send this to Claude Code", "Tell Codex about the release"])
def test_without_such_words_nothing_is_attached(words):
    assert pick_handoff(words, DOCS, now=NOW) is None


def test_a_paste_older_than_an_hour_is_not_taken():
    assert pick_handoff("Send a handoff to Claude Code", [doc(1, "pasted-text-20261204T120000Z.txt", 3700)], now=NOW) is None
    assert pick_handoff("Send a handoff to Claude Code", [doc(1, "pasted-text-x.txt", 5)], now=NOW) is None     # not the paste's own name
    assert pick_handoff("Send a handoff to Claude Code", [{"id": "d-1", "name": "pasted-text-20261204T120000Z.txt", "added_at": "garbage"}], now=NOW) is None


class Handoffs:
    def __init__(self, answer=None, raises=None):
        self.answer, self.raises, self.calls = answer, raises, []

    def __call__(self, conversation_id, owner_text):
        self.calls.append((conversation_id, owner_text))
        if self.raises:
            raise self.raises
        return self.answer


def test_the_send_carries_the_paste_and_says_so(tmp_path):
    root = str(tmp_path / "ledger")
    h = Handoffs({"name": "pasted-text-20261204T173404Z.txt", "text": HANDOFF})
    asker = agent_asker(AskService(root), handoffs=h)
    made, words = asker(CONV, "Send a handoff to claude code", "n-20261204T172649Z", ["claude-code"])
    assert made[0]["ok"] is True and made[0]["attached"]["name"] == "pasted-text-20261204T173404Z.txt"
    assert "your pasted text pasted-text-20261204T173404Z.txt" in words and "KB) went with it" in words
    rid = made[0]["request_id"]
    req = ar.load(root, rid)["request"]
    assert req["action"] == "Send a handoff to claude code" and req["attachment"]["bytes"] > ar.ACTION_MAX
    assert ar.read_attachment(root, rid).startswith("# Hand-off, 4 Dec 2026")
    # A retry of the same turn is the same request, never a second one.
    again, _ = asker(CONV, "Send a handoff to claude code", "n-20261204T172649Z", ["claude-code"])
    assert again[0]["request_id"] == rid and again[0]["created"] is False


def test_no_paste_meant_sends_his_words_alone_as_before(tmp_path):
    root = str(tmp_path / "ledger")
    asker = agent_asker(AskService(root), handoffs=Handoffs(None))
    made, words = asker(CONV, "Ask Claude Code to check the voice menu", "n-1", ["claude-code"])
    assert made[0]["ok"] is True and "attachment" not in ar.load(root, made[0]["request_id"])["request"] and "pasted text" not in words


def test_a_paste_that_cannot_be_read_whole_sends_nothing(tmp_path):
    root = str(tmp_path / "ledger")
    for exc, expect in ((ValueError("handoff_truncated"), "too long to keep whole"), (OSError("disk"), "could not be read just now")):
        asker = agent_asker(AskService(root), handoffs=Handoffs(raises=exc))
        made, words = asker(CONV, "Send a handoff to claude code", "n-2", ["claude-code", "codex"])
        assert [m["ok"] for m in made] == [False, False] and expect in words and words.startswith("Not sent.")
    assert not os.path.exists(os.path.join(root, "requests"))


def test_a_paste_over_64_kb_is_refused_with_its_size(tmp_path):
    root = str(tmp_path / "ledger")
    asker = agent_asker(AskService(root), handoffs=Handoffs({"name": "pasted-text-20261204T173404Z.txt", "text": "x" * (ar.ATTACHMENT_MAX + 5000)}))
    made, words = asker(CONV, "Send a handoff to claude code", "n-3", ["claude-code"])
    assert made[0]["ok"] is False and "at most 64 KB" in words and "Nothing" in words


def test_both_agents_get_the_same_paste(tmp_path):
    root = str(tmp_path / "ledger")
    asker = agent_asker(AskService(root), handoffs=Handoffs({"name": "pasted-text-20261204T173404Z.txt", "text": HANDOFF}))
    made, _ = asker(CONV, "Send the handoff to Claude Code and Codex", "n-4", ["claude-code", "codex"])
    assert [m["ok"] for m in made] == [True, True]
    assert ar.read_attachment(root, made[0]["request_id"]) == ar.read_attachment(root, made[1]["request_id"])


def test_the_reader_takes_the_paste_from_this_owner_s_own_conversation(monkeypatch):
    from minimoi_portal.guild_ui import conversations, mc_tools_wiring as W
    seen = {}

    class Export:
        def __init__(self):
            self.authorize = lambda cid: {"id": cid, "documents": DOCS + [doc(9, "pasted-text-20261204T175000Z.txt", 30, truncated=True)]}

    class Store:
        def document_text(self, cid, principal, doc_id):
            seen["read"] = (cid, principal, doc_id)
            return HANDOFF
    monkeypatch.setattr(W, "conversation_exporter", lambda services, principal: Export())
    monkeypatch.setattr(conversations, "conversations_of", lambda services: Store())
    read = W.handoff_reader(object(), "owner-1")
    with pytest.raises(ValueError, match="handoff_truncated"):                         # the newest paste was cut when kept: never sent part of it
        read(CONV, "Send a handoff to Claude Code")
    monkeypatch.setattr(W, "conversation_exporter", lambda services, principal: type("E", (), {"authorize": staticmethod(lambda cid: {"documents": DOCS})})())
    got = W.handoff_reader(object(), "owner-1")(CONV, "Send a handoff to Claude Code")
    assert got == {"name": "pasted-text-20261204T173404Z.txt", "text": HANDOFF} and seen["read"] == (CONV, "owner-1", "d-0000000000000002")
    assert W.handoff_reader(object(), "owner-1")(CONV, "Ask Claude Code to check the voice menu") is None
