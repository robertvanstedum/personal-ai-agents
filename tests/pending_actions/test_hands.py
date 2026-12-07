"""A task the managed helper cannot do is not sent to it. No live provider."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.pending_actions import flow
from core.pending_actions.hands import (
    DESKTOP,
    MANAGED,
    claude_code_name,
    guarded,
    hands_line,
    needs_hands,
    present_pending,
)
from core.pending_actions.store import Store

ROOT = Path(__file__).resolve().parents[2]
HOST = "The managed helper cannot do that. It needs a host. Nothing was sent."


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    """No connection mirror here. Other tests leave DATABASE_URL=postgresql://unused behind in a full run, and a mirror
    that can't be read counts as managed."""
    monkeypatch.delenv("DATABASE_URL", raising=False)


@pytest.fixture
def stores(tmp_path):
    return {
        "mc": Store(tmp_path / "mc", partner="mc"),
        "cos": Store(tmp_path / "cos", partner="cos"),
    }


@pytest.mark.parametrize("text,what", (
    ("Stop.", None),
    ("Check the voice menu.", None),
    ("Call Codex.", None),
    ("The voice menu still offers Grok while the call is on OpenAI.", None),
    ("Check localhost.", None),
    ("Check the voice on Dev.", "a host"),
    ("Open it in a browser.", "a browser"),
    ("Join the call.", "a call"),
    ("Call me when it is done.", "a call"),
    ("Open it in a browser on Dev.", "a browser and a host"),
    # Grok's #780 review: the word alone is not a host. An environment the task runs on, or a host named as one, is.
    ("Review the dev release notes.", None),
    ("Fix the dev branch tests.", None),
    ("The production release notes are ready.", None),
    ("Plan the development work.", None),
    ("Restart the dev server.", "a host"),
    ("Deploy it to staging.", "a host"),
    ("Check it in production.", "a host"),
    ("Run it on EC2.", "a host"),
    ("Look at dev.minimoi.ai.", "a host"),
    ("Look on the host.", "a host"),
))
def test_needs_hands_matches_the_owners_examples(text, what):
    assert needs_hands(text) == what


def test_check_the_voice_on_dev_is_not_sent_to_the_managed_helper(stores):
    made = flow.consider(stores["mc"], conversation="dev", partner="mc", owner="owner",
                         text="Can you tell Claude Code to check the voice on dev?")
    assert made["spoken"] == "Saved for your approval: to Claude Code, check the voice on Dev."
    asked = []

    def ask(row):
        asked.append(row["text"])
        return "req-1"

    result = flow.approve(stores["mc"], "dev", made["action"]["id"],
                          sender=lambda row: guarded(row, ask=ask, managed=True))
    assert asked == []
    assert result["sent"] is False
    assert result["spoken"] == HOST
    assert stores["mc"].pending("dev")[0]["state"] == "pending"
    assert stores["mc"].pending("dev")[0].get("receipt") is None


def test_an_ordinary_command_is_still_sent_while_the_helper_holds_the_address(stores):
    made = flow.consider(stores["mc"], conversation="menu", partner="mc", owner="owner",
                         text="Tell Claude Code to check the voice menu.")
    asked = []

    def ask(row):
        asked.append(row["text"])
        return "req-2"

    result = flow.approve(stores["mc"], "menu", made["action"]["id"],
                          sender=lambda row: guarded(row, ask=ask, managed=True))
    assert asked == ["Check the voice menu."]
    assert result["sent"] is True and result["spoken"] == flow.SENT_LINE


def test_the_desktop_session_is_sent_the_host_command(stores):
    row = stores["mc"].save(conversation="desk", owner="owner", kind="send",
                            text="Check the voice on Dev.", addressee="Claude Code")
    asked = []

    def ask(pending):
        asked.append(pending["text"])
        return "req-3"

    result = flow.approve(stores["mc"], "desk", row["id"],
                          sender=lambda pending: guarded(pending, ask=ask, managed=False))
    assert asked == ["Check the voice on Dev."]
    assert result["sent"] is True


def test_codex_is_sent_a_host_command_and_call_codex_is_a_message(stores):
    host = stores["mc"].save(conversation="codex", owner="owner", kind="send",
                             text="Check the voice on Dev.", addressee="Codex")
    asked = []

    def ask(row):
        asked.append((row["addressee"], row["text"]))
        return "req-4"

    sent = flow.approve(stores["mc"], "codex", host["id"],
                        sender=lambda row: guarded(row, ask=ask, managed=True))
    assert sent["sent"] is True and asked == [("Codex", "Check the voice on Dev.")]
    assert needs_hands("Call Codex.") is None
    message = flow.consider(stores["mc"], conversation="ping", partner="mc", owner="owner",
                            text="Tell Claude Code to call Codex about the voice menu.")
    assert message["action"]["text"] == "Call Codex about the voice menu."
    assert needs_hands(message["action"]["text"]) is None
    again = flow.approve(stores["mc"], "ping", message["action"]["id"],
                         sender=lambda row: guarded(row, ask=ask, managed=True))
    assert again["sent"] is True
    assert asked[-1] == ("Claude Code", "Call Codex about the voice menu.")


def test_chief_of_staff_uses_the_same_guard_and_does_not_deliver(stores):
    refused = flow.consider(stores["cos"], conversation="hers", partner="cos", owner="owner",
                            text="Can you tell Claude Code to check the voice on dev?")
    assert refused["outcome"] == "not_here" and stores["cos"].pending_count("hers") == 0
    row = stores["cos"].save(conversation="hers", owner="owner", kind="send",
                             text="Check the voice on Dev.", addressee="Claude Code")
    asked = []
    held = flow.approve(stores["cos"], "hers", row["id"],
                        sender=lambda pending: guarded(pending, ask=lambda item: asked.append(item) or "req",
                                                       managed=True))
    assert asked == []
    assert held["sent"] is False and held["spoken"] == HOST
    assert stores["cos"].pending("hers")[0]["state"] == "pending"
    from domains.cos.pending_routes import platform_hold
    quiet = flow.approve(stores["cos"], "hers", row["id"], sender=platform_hold())
    assert quiet["sent"] is False and quiet["spoken"] == flow.NOT_SENT_LINE
    assert stores["cos"].pending("hers")[0]["state"] == "pending"


def test_the_saved_row_names_the_helper_and_says_why_before_approval(tmp_path):
    store = Store(tmp_path / "rows", partner="mc")
    store.save(conversation="row", owner="owner", kind="send",
               text="Check the voice on Dev.", addressee="Claude Code")
    store.save(conversation="row", owner="owner", kind="send",
               text="Stop.", addressee="Codex")
    root = str(tmp_path / "ledger")
    held = _hold(root)
    try:
        assert claude_code_name(root) == MANAGED
        items = present_pending(store.pending("row"), root)
    finally:
        held.release()
    by_who = {item["addressee"]: item for item in items}
    assert by_who["Claude Code"]["receiver"] == MANAGED
    assert by_who["Claude Code"]["held"] == HOST
    assert "receiver" not in by_who["Codex"] and "held" not in by_who["Codex"]
    assert claude_code_name(root) == DESKTOP
    desktop = present_pending(store.pending("row"), root)
    claude = next(item for item in desktop if item["addressee"] == "Claude Code")
    assert claude["receiver"] == DESKTOP and "held" not in claude
    assert present_pending(store.pending("row"), None)[0].get("receiver") is None


def test_the_portal_sender_does_not_ask_while_the_lease_is_held(tmp_path, monkeypatch):
    root = str(tmp_path / "ledger")
    held = _hold(root)
    asked = []

    class Svc:
        def ask(self, *_a, **_k):
            asked.append(True)
            return [{"ok": True, "request_id": "req-live"}]

    svc = Svc()
    svc.root = root
    import minimoi_portal.guild_ui.agent_ask as agent_ask
    monkeypatch.setattr(agent_ask, "service", lambda: svc)
    from minimoi_portal.guild_ui.pending_api import platform_sender
    try:
        refused = platform_sender()({
            "id": "a1", "kind": "send", "addressee": "Claude Code",
            "text": "Check the voice on Dev.", "conversation": "c",
        })
        sent = platform_sender()({
            "id": "a2", "kind": "send", "addressee": "Claude Code",
            "text": "Stop.", "conversation": "c",
        })
    finally:
        held.release()
    assert asked == [True]
    assert refused["refused"] is True and refused["spoken"] == HOST
    assert sent == "req-live"
    page = (ROOT / "minimoi_portal/guild_ui/static/js/conversation.js").read_text()
    cos = (ROOT / "domains/cos/templates/cos_ui.html").read_text()
    assert "item.held" in page and "item.held" in cos
    assert hands_line("a host") == HOST


class _Hold:
    """Another process holds the lease. On macOS a lock in this process does not block it."""

    def __init__(self, root):
        folder = os.path.join(root, "connection", "claude-code")
        os.makedirs(folder, mode=0o700)
        with open(os.path.join(folder, "lease.json"), "w", encoding="utf-8") as handle:
            json.dump({"session_id": "managed-session", "provider": "claude", "pid": 1}, handle)
        lock = os.path.join(folder, "lease.lock")
        self.proc = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,os,sys\n"
             "fd=os.open(sys.argv[1], os.O_RDWR|os.O_CREAT, 0o600)\n"
             "fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "print('held', flush=True)\n"
             "sys.stdin.readline()\n",
             lock],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        )
        line = self.proc.stdout.readline()
        if line.strip() != "held":
            self.release()
            raise RuntimeError("lease was not held")

    def release(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.write("\n")
                self.proc.stdin.flush()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def _hold(root):
    return _Hold(root)
