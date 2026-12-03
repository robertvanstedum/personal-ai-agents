"""Slice 1 of spec 770: save, show, and approve. No live provider."""
from __future__ import annotations

from pathlib import Path

import pytest

from core.mc_tools.policy import HANDLERS
from core.mc_tools.read_only import READ_TOOLS
from core.pending_actions import flow
from core.pending_actions.classify import classify
from core.pending_actions.draft import (
    ACTION_READ,
    ACTION_WRITES,
    BOARD_MUTATIONS,
    MC_PROPOSAL,
    NATIVE,
    TASK_READ,
    TASK_WRITES,
    DraftRefused,
    admit_mc,
    cos_acting,
    cos_blocked,
    mark_note,
    mark_run,
    mark_turn,
    mc_allowed,
    note_marked,
    refused,
)
from core.pending_actions.store import LONG, Store, present
from core.pending_actions.voice import park
from core.pending_actions.words import parse

ROOT = Path(__file__).resolve().parents[2]
TELL = "Tell Claude Code the voice menu still offers Grok while the call is on OpenAI."
LINES = (
    ("Notify Claude Code of a defect.", "empty"),
    ("Notify Claude Code of a serious defect.", "empty"),
    ("Notify Claude Code about the defect.", "empty"),
    ("Tell Claude Code about it.", "empty"),
    ("Tell Codex to stop.", "send"),
    ("Tell Claude Code that the Voice menu offers Grok while the call is on OpenAI.", "send"),
)


class Send:
    def __init__(self):
        self.rows = []

    def __call__(self, row):
        self.rows.append(dict(row))
        return "receipt-" + row["id"]


class DraftSend(Send):
    runs_drafts = True


@pytest.fixture
def stores(tmp_path):
    return {
        "mc": Store(tmp_path / "mc", partner="mc"),
        "cos": Store(tmp_path / "cos", partner="cos"),
    }


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_empty_table(stores, partner):
    store = stores[partner]
    for line, kind in LINES:
        reading = classify(line)
        assert reading is not None and reading.kind == kind, line
        made = flow.consider(store, conversation="c1", partner=partner, owner="owner", text=line)
        if kind == "empty":
            assert made["outcome"] == "empty"
            assert store.pending_count("c1") == 0
            assert made["spoken"] == flow.EMPTY_LINE
        else:
            assert made["outcome"] == "saved"
            assert made["action"]["text"] == line


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_1_approved_sends_once(stores, partner):
    store, sender = stores[partner], Send()
    made = flow.consider(store, conversation="phone", partner=partner, owner="owner", text=TELL)
    assert made["spoken"] == flow.SAVED_LINE
    assert made["action"]["text"] == TELL
    first = flow.take_reply(store, conversation="phone", text="approved", latest_is_action=True,
                            owner="owner", sender=sender)
    assert first["sent"] is True and first["spoken"] == flow.SENT_LINE
    assert sender.rows[0]["text"] == TELL
    second = flow.take_reply(store, conversation="phone", text="approved", latest_is_action=True,
                             owner="owner", sender=sender)
    assert second["sent"] is False and second["outcome"] == "gone"
    assert len(sender.rows) == 1


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_2_approve_does_not_need_a_call(stores, partner):
    store, sender = stores[partner], Send()
    flow.consider(store, conversation="desk", partner=partner, owner="owner", text=TELL, source="voice")
    result = flow.approve(store, "desk", store.pending("desk")[0]["id"], sender=sender)
    assert result["sent"] is True
    assert len(sender.rows) == 1


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_3_yes_in_the_window_and_not_with_extra_words(stores, partner):
    store, sender = stores[partner], Send()
    flow.consider(store, conversation="call", partner=partner, owner="owner", text=TELL)
    assert parse("yes, and also tell Codex") is None
    extra = flow.take_reply(store, conversation="call", text="yes, and also tell Codex",
                            latest_is_action=True, owner="owner", sender=sender)
    assert extra["handled"] is False and sender.rows == []
    assert flow.spoken_yes_allowed(window_open=True, pending_count=1) is True
    yes = flow.apply_spoken_yes(store, conversation="call", window_open=True, sender=sender)
    assert yes["sent"] is True and len(sender.rows) == 1
    again = flow.apply_spoken_yes(store, conversation="call", window_open=True, sender=sender)
    assert again["sent"] is False and len(sender.rows) == 1


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_4_yes_too_late_and_typed_yes_when_it_is_not_last(stores, partner):
    store, sender = stores[partner], Send()
    flow.consider(store, conversation="later", partner=partner, owner="owner", text=TELL)
    late = flow.apply_spoken_yes(store, conversation="later", window_open=False, sender=sender)
    assert late["sent"] is False and sender.rows == []
    typed = flow.take_reply(store, conversation="later", text="yes", latest_is_action=False,
                            owner="owner", sender=sender)
    assert typed["outcome"] == "ignored" and sender.rows == []
    still = flow.take_reply(store, conversation="later", text="yes", latest_is_action=True,
                            owner="owner", sender=sender)
    assert still["sent"] is True


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_5_two_waiting(stores, partner):
    store, sender = stores[partner], Send()
    flow.consider(store, conversation="two", partner=partner, owner="owner", text=TELL)
    flow.consider(store, conversation="two", partner=partner, owner="owner",
                  text="Open a ticket for the dropped calls, title and what we know.")
    assert store.pending_count("two") == 2
    for words in ("yes", "approved"):
        result = flow.take_reply(store, conversation="two", text=words, latest_is_action=True,
                                 owner="owner", sender=sender)
        assert result["outcome"] == "ignored"
    assert flow.apply_spoken_yes(store, conversation="two", window_open=True, sender=sender)["sent"] is False
    named = flow.take_reply(store, conversation="two", text="approve the one to Claude Code",
                            latest_is_action=False, owner="owner", sender=sender)
    assert named["sent"] is True and sender.rows[0]["addressee"] == "Claude Code"
    both = flow.take_spoken(store, conversation="two", text="approve both", window_open=False,
                            owner="owner", sender=sender)
    assert both["ran"] is True
    assert any(item["outcome"] == "runs_next" for item in both["results"])
    assert store.pending_count("two") == 0


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_6_and_7_a_draft_is_written_and_not_saved_until_approval(stores, partner):
    store, sender = stores[partner], DraftSend()
    for line in ("Open a ticket for the dropped calls, title and what we know.",
                 "Make a spec of the approval flow."):
        before = len(sender.rows)
        made = flow.consider(store, conversation="draft", partner=partner, owner="owner", text=line)
        assert made["outcome"] == "draft" and made["action"]["preparing"] is True
        assert made["action"]["title"] == "Preparing the draft."
        assert len(sender.rows) == before
        action_id = made["action"]["id"]
        body = "Dropped calls\n\nWhat we know.\n\nThe calls ended before End."
        kept = flow.keep_draft(store, "draft", action_id, body)
        assert kept["action"]["text"] == body and kept["action"]["preparing"] is False
        assert len(sender.rows) == before
        approved = flow.approve(store, "draft", action_id, sender=sender)
        assert approved["sent"] is True and sender.rows[-1]["text"] == body
        again = flow.approve(store, "draft", action_id, sender=sender)
        assert again["sent"] is False
    assert len(sender.rows) == 2


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_8_a_saved_action_survives_without_end(stores, partner):
    store = stores[partner]
    made = flow.consider(store, conversation="drop", partner=partner, owner="owner", text=TELL)
    assert store.get("drop", made["action"]["id"])["state"] == "pending"


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_9_gone(stores, partner):
    store, sender = stores[partner], Send()
    made = flow.consider(store, conversation="gone", partner=partner, owner="owner", text=TELL)
    action_id = made["action"]["id"]
    assert flow.drop(store, "gone", action_id)["outcome"] == "dropped"
    later = flow.approve(store, "gone", action_id, sender=sender)
    assert later["outcome"] == "gone" and later["spoken"] == flow.GONE_LINE and sender.rows == []


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_change_drops_the_old_id(stores, partner):
    store, sender = stores[partner], Send()
    made = flow.consider(store, conversation="edit", partner=partner, owner="owner", text="Tell Codex to stop.")
    old = made["action"]["id"]
    changed = flow.take_reply(store, conversation="edit", text="change it: Tell Codex to check the voice menu.",
                              latest_is_action=True, owner="owner", sender=sender)
    assert changed["replaced"] == old
    assert flow.approve(store, "edit", old, sender=sender)["outcome"] == "gone"
    new_id = changed["action"]["id"]
    assert flow.approve(store, "edit", new_id, sender=sender)["sent"] is True
    assert sender.rows[0]["text"].startswith("Tell Codex to check")


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_private_writes_nothing(stores, partner, tmp_path):
    store = stores[partner]
    result = flow.consider(store, conversation="private:owner:sitting", partner=partner, owner="owner",
                           text=TELL, private=True)
    assert result["outcome"] == "private"
    assert result["spoken"] == flow.PRIVATE_LINE
    assert list(Path(store.root).glob("*.json")) == []


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_alias_and_button_and_a_repeat_request(stores, partner):
    store, sender = stores[partner], Send()
    row = store.save(conversation="cards", owner="owner", kind="send", text=TELL, addressee="Claude Code",
                     wrapped={"kind": "card", "code": "S-AB12"}, request_id="req-1")
    again = store.save(conversation="cards", owner="owner", kind="send", text="other", addressee="Codex",
                       request_id="req-1")
    assert again["id"] == row["id"]
    alias = flow.take_reply(store, conversation="cards", text="yes S-AB12", latest_is_action=False,
                            owner="owner", sender=sender)
    assert alias["sent"] is True and len(sender.rows) == 1
    button = flow.approve(store, "cards", row["id"], sender=sender)
    assert button["sent"] is False


def test_long_document_is_title_and_outline_until_opened(tmp_path):
    store = Store(tmp_path / "docs", partner="mc")
    body = "Approval flow\n\n" + ("The window is 30 seconds.\n" * 40)
    assert len(body) > LONG
    row = store.save(conversation="spec", owner="owner", kind="draft", text=body, preparing=False)
    shown = present(row, full=False)
    assert shown["title"] == "Approval flow"
    assert "outline" in shown and "text" not in shown
    assert len(shown["outline"]) <= 400
    full = present(row, full=True)
    assert full["text"] == body
    assert flow.read_action(store, "spec", row["id"])["text"] == body
    assert "text" not in flow.listing(store, "spec")["items"][0]


def test_a_draft_cannot_act_for_master_craftsman():
    note = "draft-note"
    assert mc_allowed(note, "minimoi_repository_save") is True
    mark_note(note)
    assert note_marked(note)
    acted = []
    for handler in HANDLERS.values():
        tool = handler.tool
        allowed = mc_allowed(note, tool)
        if tool in READ_TOOLS or tool in MC_PROPOSAL:
            assert allowed, tool
        else:
            assert allowed is False, tool
            acted.append(tool)
    assert "minimoi_repository_save" in acted
    assert "minimoi_agent_ask" in acted
    assert "minimoi_issue_create" not in acted
    with pytest.raises(DraftRefused):
        admit_mc(note, "minimoi_repository_save")
    admit_mc(note, "minimoi_issue_create")
    text = (ROOT / "core/mc_tools/service.py").read_text()
    assert "admit_mc" in text


def _quoted(blob):
    import re
    return frozenset(re.findall(r'"([^"]+)"', blob))


def _top_keys(blob):
    """Keys of the outer dict. Quoted strings inside a value are not keys."""
    keys = set()
    depth = 0
    i = 0
    in_str = False
    while i < len(blob):
        ch = blob[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            end = blob.find('"', i + 1)
            if end < 0:
                break
            if depth == 1:
                nxt = end + 1
                while nxt < len(blob) and blob[nxt] in " \t\n":
                    nxt += 1
                if nxt < len(blob) and blob[nxt] == ":":
                    keys.add(blob[i + 1:end])
            i = end + 1
            continue
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
        i += 1
    return frozenset(keys)


def _update_ops(text):
    """Operation names passed to ARGS.update. Set members inside the values are not names."""
    import re
    names = set()
    for match in re.finditer(r"\bARGS\.update\(", text):
        depth = 1
        i = match.end()
        start = i
        in_str = False
        while i < len(text) and depth:
            ch = text[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
                i += 1
                continue
            if ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        body = text[start:i]
        # Keywords sit outside nested braces. Drop the braced values first.
        flat = re.sub(r"\{[^{}]*\}", "", body)
        names.update(re.findall(r"(\w+)\s*=", flat))
    return frozenset(names)


def _brace(text, marker):
    start = text.index(marker) + len(marker)
    depth = 0
    for i, ch in enumerate(text[start:], start):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    raise AssertionError(marker)


def test_a_draft_cannot_act_for_chief_of_staff():
    import re
    acting = set(cos_acting())
    listener = (ROOT / "domains/cos/tool_listener.py").read_text()
    native = _quoted(re.search(r"NATIVE_TOOLS = frozenset\(\{([^}]+)\}\)", listener).group(1))
    assert native == NATIVE
    task_reads = _quoted(re.search(r'"cos_tasks": frozenset\(\{([^}]+)\}\)', listener).group(1))
    assert task_reads == TASK_READ
    actions = (ROOT / "domains/cos/store/actions_v2.py").read_text()
    action_reads = _quoted(re.search(r"READS = frozenset\(\{([^}]+)\}\)", actions).group(1))
    action_args = _top_keys(_brace(actions, "ARGS = "))
    assert action_reads == ACTION_READ
    assert action_args - action_reads == ACTION_WRITES
    board = _quoted(re.search(r"MUTATIONS = frozenset\(\{([^}]+)\}\)",
                              (ROOT / "domains/cos/board_tool.py").read_text()).group(1))
    assert board == BOARD_MUTATIONS
    tasks = (ROOT / "domains/cos/task_tools.py").read_text()
    task_ops = _top_keys(_brace(tasks, "ARGS = ")) | _update_ops(tasks)
    assert task_ops - TASK_READ - frozenset({"propose"}) == TASK_WRITES
    for tool in native:
        assert (tool, None) in acting and cos_blocked(tool, None) is True
    for op in TASK_WRITES:
        assert cos_blocked("cos_tasks", op) is True and ("cos_tasks", op) in acting
    for op in ACTION_WRITES:
        assert cos_blocked("cos_actions", op) is True and ("cos_actions", op) in acting
    for op in BOARD_MUTATIONS:
        assert cos_blocked("cos_board", op) is True and ("cos_board", op) in acting
    assert ("cos_send_to_mc", "send") in acting and cos_blocked("cos_send_to_mc", "send") is True
    assert cos_blocked("cos_tasks", "propose") is False
    assert cos_blocked("cos_tasks", "repository_read") is False
    assert cos_blocked("cos_board", "read") is False
    assert cos_blocked("cos_actions", "list") is False
    assert refused("exec", None, run_id="run-1") is False
    mark_run("run-1")
    mark_turn("turn-1")
    for name, op in acting:
        assert refused(name, op, turn_id="turn-1") is True
        assert refused(name, op, run_id="run-1") is True
    assert refused("cos_tasks", "propose", turn_id="turn-1") is False
    assert refused("cos_tasks", "repository_read", run_id="run-1") is False
    assert "draft_refused" in listener
    binding = (ROOT / "domains/cos/binding.py").read_text()
    assert "mark_turn" in binding and "mark_run" in binding


def test_voice_parks_a_save_and_does_not_arm_yes_for_two():
    saved, slot, confirmed = park(
        {"outcome": "saved", "pending_count": 1, "action": {"id": "pa-1", "text": TELL, "text_hash": "abc"}},
        item="t3", now=10, answer_s=30)
    assert saved["decision"] == "ask" and saved["saved"] is True and confirmed is False
    assert slot["tool"] == "pending" and slot["state"] == "asked" and slot["expires"] == 40
    draft, draft_slot, draft_confirmed = park(
        {"outcome": "draft", "pending_count": 1, "action": {"id": "pa-2", "text": "Make a spec", "text_hash": "def"}},
        item="t4", now=10, answer_s=30)
    assert draft["decision"] == "confirm" and draft["draft"] is True and draft_confirmed is True
    assert draft_slot["draft"] is True
    _second, waiting, _no = park(
        {"outcome": "saved", "pending_count": 2, "action": {"id": "pa-3", "text": TELL, "text_hash": "abc"}},
        item="t5", now=10, answer_s=30)
    assert waiting["state"] == "waiting" and waiting["screen"] is True and waiting["asked_at"] is None
    empty, none, _ = park({"outcome": "empty", "spoken": flow.EMPTY_LINE}, item="t6", now=10, answer_s=30)
    assert empty["line"] == flow.EMPTY_LINE and none is None


def test_spec_keeps_the_review_notes():
    text = (ROOT / "docs/specs/spec_770_approval_and_send_now_2026-12-03.md").read_text()
    assert "noun phrase, with no verb" in text
    assert "not saved until he approves" in text
    assert "title and an outline" in text
    assert "4,000 characters" in text
    assert "Slice 2 and slice 3 are not built." in text


def test_readme_and_architecture_match_main():
    import subprocess
    for name in ("README.md", "ARCHITECTURE.md"):
        current = (ROOT / name).read_text()
        main = subprocess.check_output(["git", "show", f"origin/main:{name}"], cwd=ROOT, text=True)
        assert current == main
