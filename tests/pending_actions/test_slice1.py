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
        elif partner == "cos":
            assert made["outcome"] == "not_here"
            assert made["spoken"] == flow.NOT_HERE_LINE
            assert store.pending_count("c1") == 0
        else:
            assert made["outcome"] == "saved"
            assert made["action"]["text"] == reading.text
            assert made["spoken"].startswith(f"Saved for your approval: to {reading.addressee}, ")


def test_case_1_master_craftsman_sends_once_and_chief_of_staff_does_not_save(stores):
    mc, sender = stores["mc"], Send()
    made = flow.consider(mc, conversation="phone", partner="mc", owner="owner", text=TELL)
    assert made["spoken"] == "Saved for your approval: to Claude Code, the voice menu still offers Grok while the call is on OpenAI."
    assert made["action"]["text"] == "The voice menu still offers Grok while the call is on OpenAI."
    first = flow.take_reply(mc, conversation="phone", text="approved", is_latest=True,
                            owner="owner", sender=sender)
    assert first["sent"] is True and first["spoken"] == flow.SENT_LINE
    assert sender.rows[0]["text"] == "The voice menu still offers Grok while the call is on OpenAI."
    second = flow.take_reply(mc, conversation="phone", text="approved", is_latest=True,
                             owner="owner", sender=sender)
    assert second["handled"] is False and second["sent"] is False and second["outcome"] == "gone"
    assert len(sender.rows) == 1
    cos = stores["cos"]
    hers = flow.consider(cos, conversation="phone", partner="cos", owner="owner", text=TELL)
    assert hers["outcome"] == "not_here" and hers["spoken"] == flow.NOT_HERE_LINE
    assert cos.pending_count("phone") == 0 and list(cos.root.glob("*.json")) == []


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_2_approve_does_not_need_a_call(stores, partner):
    store, sender = stores[partner], Send()
    store.save(conversation="desk", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    result = flow.approve(store, "desk", store.pending("desk")[0]["id"], sender=sender)
    assert result["sent"] is True
    assert len(sender.rows) == 1


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_3_yes_in_the_window_and_not_with_extra_words(stores, partner):
    store, sender = stores[partner], Send()
    store.save(conversation="call", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    assert parse("yes, and also tell Codex") is None
    extra = flow.take_reply(store, conversation="call", text="yes, and also tell Codex",
                            is_latest=True, owner="owner", sender=sender)
    assert extra["handled"] is False and sender.rows == []
    assert flow.spoken_yes_allowed(window_open=True, pending_count=1) is True
    yes = flow.apply_spoken_yes(store, conversation="call", window_open=True, sender=sender)
    assert yes["sent"] is True and len(sender.rows) == 1
    again = flow.apply_spoken_yes(store, conversation="call", window_open=True, sender=sender)
    assert again["sent"] is False and len(sender.rows) == 1


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_4_yes_too_late_and_typed_yes_when_it_is_not_last(stores, partner):
    store, sender = stores[partner], Send()
    store.save(conversation="later", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    late = flow.apply_spoken_yes(store, conversation="later", window_open=False, sender=sender)
    assert late["sent"] is False and sender.rows == []
    typed = flow.take_reply(store, conversation="later", text="yes", is_latest=False,
                            owner="owner", sender=sender)
    assert typed["handled"] is False and typed["outcome"] == "ignored" and sender.rows == []
    still = flow.take_reply(store, conversation="later", text="yes", is_latest=True,
                            owner="owner", sender=sender)
    assert still["sent"] is True


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_5_two_waiting(stores, partner):
    store, sender = stores[partner], Send()
    store.save(conversation="two", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    store.save(conversation="two", owner="owner", kind="send", text="Tell Codex the tests fail on main.",
               addressee="Codex")
    assert store.pending_count("two") == 2
    for words in ("yes", "approved"):
        result = flow.take_reply(store, conversation="two", text=words, is_latest=True,
                                 owner="owner", sender=sender)
        assert result["handled"] is False and result["outcome"] == "ignored"
    assert flow.apply_spoken_yes(store, conversation="two", window_open=True, sender=sender)["sent"] is False
    named = flow.take_reply(store, conversation="two", text="approve the one to Claude Code",
                            is_latest=False, owner="owner", sender=sender)
    assert named["sent"] is True and sender.rows[0]["addressee"] == "Claude Code"
    both = flow.take_spoken(store, conversation="two", text="approve both", window_open=False,
                            owner="owner", sender=sender)
    assert both["ran"] is True and all(item["sent"] for item in both["results"])
    assert store.pending_count("two") == 0


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_6_and_7_a_ticket_or_a_spec_is_not_parked(stores, partner):
    """Slice 1 does not wrap a proposal, so it does not park a ticket or a document."""
    store, sender = stores[partner], DraftSend()
    for line in ("Open a ticket for the dropped calls, title and what we know.",
                 "Make a spec of the approval flow.",
                 "Make a note that we should write the spec."):
        assert flow.consider(store, conversation="draft", partner=partner, owner="owner", text=line) is None
    assert store.pending_count("draft") == 0 and sender.rows == []


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_8_a_saved_action_survives_without_end(stores, partner):
    store = stores[partner]
    made = store.save(conversation="drop", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    assert store.get("drop", made["id"])["state"] == "pending"


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_case_9_gone(stores, partner):
    store, sender = stores[partner], Send()
    made = store.save(conversation="gone", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    action_id = made["id"]
    assert flow.drop(store, "gone", action_id)["outcome"] == "dropped"
    later = flow.approve(store, "gone", action_id, sender=sender)
    assert later["outcome"] == "gone" and later["spoken"] == flow.GONE_LINE and sender.rows == []


@pytest.mark.parametrize("partner", ("mc", "cos"))
def test_change_drops_the_old_id(stores, partner):
    store, sender = stores[partner], Send()
    made = store.save(conversation="edit", owner="owner", kind="send", text="Tell Codex to stop.", addressee="Codex")
    old = made["id"]
    changed = flow.take_reply(store, conversation="edit", text="change it: Tell Codex to check the voice menu.",
                              is_latest=True, owner="owner", sender=sender)
    assert changed["replaced"] == old
    assert flow.approve(store, "edit", old, sender=sender)["outcome"] == "gone"
    new_id = changed["action"]["id"]
    assert flow.approve(store, "edit", new_id, sender=sender)["sent"] is True
    assert sender.rows[0]["text"] == "Check the voice menu."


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
    alias = flow.take_reply(store, conversation="cards", text="yes S-AB12", is_latest=False,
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
        # Listed, and not stopped. The runtime reports the call and does not wait.
        assert (tool, None) not in acting and cos_blocked(tool, None) is False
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
    assert refused("exec", None, run_id="run-1") is False
    assert refused("write", None, turn_id="turn-1") is False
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
    assert draft is None and draft_slot is None and draft_confirmed is False
    _second, waiting, _no = park(
        {"outcome": "saved", "pending_count": 2, "action": {"id": "pa-3", "text": TELL, "text_hash": "abc"}},
        item="t5", now=10, answer_s=30)
    assert waiting["state"] == "waiting" and waiting["screen"] is True and waiting["asked_at"] is None
    empty, none, _ = park({"outcome": "empty", "spoken": flow.EMPTY_LINE}, item="t6", now=10, answer_s=30)
    assert empty["line"] == flow.EMPTY_LINE and none is None


def test_b5_a_longer_sentence_is_saved_and_a_ticket_is_not_classified():
    saved = (
        "Could you tell Claude Code that the build is broken?",
        "Can you ask Codex whether the nightly run passed?",
        "Tell Codex the tests fail on main.",
        "Tell Claude Code the Voice menu shows Grok.",
    )
    for line in saved:
        reading = classify(line)
        assert reading is not None and reading.kind == "send", line
    for line in ("Do this ticket.", "Close issue 755.", "Make a note that we should write the spec."):
        assert classify(line) is None, line


def test_a_yes_with_nothing_waiting_is_not_consumed_and_a_card_code_still_parses(stores):
    store = stores["mc"]
    yes = flow.take_reply(store, conversation="chat", text="yes", is_latest=True,
                          owner="owner", sender=Send())
    assert yes["handled"] is False
    code = flow.take_reply(store, conversation="chat", text="yes S-U4WS", is_latest=True,
                           owner="owner", sender=Send())
    assert code["handled"] is False
    from minimoi_portal.guild_ui.send_cards import parse_reply
    assert parse_reply("yes S-U4WS") == ("yes", "S-U4WS", "")
    page = (ROOT / "minimoi_portal/guild_ui/static/js/conversation.js").read_text()
    assert "body.handled !== false" in page
    cos_page = (ROOT / "domains/cos/templates/cos_ui.html").read_text()
    # Since 18 Dec the CoS page is stricter: a reply with no true/false "handled" is an error, and only a true one counts.
    assert "typeof body?.handled !== 'boolean'" in cos_page and "if (!body.handled ||" in cos_page


def test_the_server_decides_that_the_action_is_last(stores):
    store = stores["mc"]
    store.save(conversation="last", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    assert flow.owner_latest(store, "last") is True
    store.mark_owner_line("last")
    assert flow.owner_latest(store, "last") is False
    missed = flow.take_reply(store, conversation="last", text="yes", is_latest=flow.owner_latest(store, "last"),
                             owner="owner", sender=Send())
    assert missed["handled"] is False and store.pending_count("last") == 1
    route = (ROOT / "minimoi_portal/guild_ui/pending_api.py").read_text()
    assert "owner_latest" in route and "latest_is_action" not in route.split("def reply_pending")[1].split("def approve")[0]


def test_a_partner_line_after_the_save_means_a_typed_yes_is_not_the_approval(stores):
    store = stores["mc"]
    store.save(conversation="asked", owner="owner", kind="send", text=TELL, addressee="Claude Code")
    assert flow.owner_latest(store, "asked") is True
    store.mark_partner_line("asked")
    assert flow.owner_latest(store, "asked") is False
    missed = flow.take_reply(store, conversation="asked", text="yes", is_latest=False,
                             owner="owner", sender=Send())
    assert missed["handled"] is False and store.pending_count("asked") == 1
    sent = flow.take_reply(store, conversation="asked", text="approved", is_latest=False,
                           owner="owner", sender=Send())
    assert sent["sent"] is True and store.pending_count("asked") == 0


def test_the_saved_action_is_the_command_and_approval_binds_to_that_text(stores):
    from core.pending_actions.store import text_hash
    line = "Can you tell Claude Code to check the voice on dev?"
    made = flow.consider(stores["mc"], conversation="cmd", partner="mc", owner="owner", text=line)
    assert made["spoken"] == "Saved for your approval: to Claude Code, check the voice on Dev."
    assert made["action"]["text"] == "Check the voice on Dev."
    assert made["action"]["addressee"] == "Claude Code"
    assert made["action"]["text_hash"] == text_hash(made["spoken"])
    sender = Send()
    approved = flow.approve(stores["mc"], "cmd", made["action"]["id"], sender=sender,
                            expected_hash=made["action"]["text_hash"])
    assert approved["sent"] is True and sender.rows[0]["text"] == "Check the voice on Dev."
    other = flow.consider(stores["mc"], conversation="cmd2", partner="mc", owner="owner", text=line)
    refused = flow.approve(stores["mc"], "cmd2", other["action"]["id"], sender=Send(),
                           expected_hash=text_hash("Can you tell Claude Code to check the voice on dev?"))
    assert refused.get("sent") is not True and stores["mc"].pending_count("cmd2") == 1


def test_an_unrecognised_agent_line_is_saved_and_a_ticket_is_not(stores):
    from core.pending_actions.classify import classify, unrecognised_send
    line = "Loop in Codex on the release plan for Friday."
    assert classify(line).text == unrecognised_send(line).text == line      # known as a loop-in since issue 779
    reading = unrecognised_send(line)
    assert reading is not None and reading.kind == "send" and reading.addressee == "Codex" and reading.text == line
    made = flow.consider(stores["mc"], conversation="loop", partner="mc", owner="owner", text=line)
    assert made["outcome"] == "saved" and made["action"]["text"] == line and made["action"]["addressee"] == "Codex"
    refused = flow.consider(stores["cos"], conversation="loop", partner="cos", owner="owner", text=line)
    assert refused["outcome"] == "not_here" and stores["cos"].pending_count("loop") == 0
    assert unrecognised_send("What did Codex say about Friday?") is None
    assert flow.consider(stores["mc"], conversation="loop", partner="mc", owner="owner",
                         text="What did Codex say about Friday?") is None
    assert unrecognised_send("Do this ticket.") is None
    assert classify("Do this ticket.") is None
    assert flow.consider(stores["mc"], conversation="loop", partner="mc", owner="owner", text="Do this ticket.") is None


def test_a_failed_send_is_still_waiting(stores):
    store = stores["mc"]
    store.save(conversation="fail", owner="owner", kind="send", text=TELL, addressee="Claude Code")

    class Down:
        def __call__(self, row):
            raise RuntimeError("delivery failed")

    result = flow.approve(store, "fail", store.pending("fail")[0]["id"], sender=Down())
    assert result["sent"] is False and result["spoken"] == flow.NOT_SENT_LINE
    assert store.pending("fail")[0]["state"] == "pending"
    again = flow.approve(store, "fail", store.pending("fail")[0]["id"], sender=Send())
    assert again["sent"] is True


def test_a_draft_flag_reaches_the_worker_and_an_acting_tool_is_refused():
    import threading
    from flask import Flask
    from core.realtime_voice import direct_host
    from core.pending_actions.draft import DraftRefused, admit_mc, drafting_now, mark_note
    seen = {}

    class Adapter:
        person = {"domain": "mc", "name": "Master Craftsman"}
        receipts = direct_host.Receipts(("reply",))

        class store:
            @staticmethod
            def put(handle, sid, rec):
                return direct_host.Put("stored")

            @staticmethod
            def keep(*_a, **_k):
                return None

        def typed_turn(self, handle, principal, sid, n, name, text, *, item, read_only=False, draft=False):
            seen["draft"] = draft
            seen["context"] = drafting_now()
            seen["worker"] = threading.current_thread().name
            if draft:
                mark_note("draft-note")
            try:
                admit_mc("draft-note", "minimoi_repository_save")
                seen["refused"] = False
            except DraftRefused:
                seen["refused"] = True
            admit_mc("draft-note", "minimoi_issue_create")
            return {"ok": True, "outcome": "done", "spoken": "A proposal."}

        def in_line(self, sid, item):
            return False

    class Sessions:
        def settle(self, *_a, **_k):
            return None

        def offer(self, *_a, **_k):
            return None

        def told_when_done(self, *_a, **_k):
            return False

        def announce(self, *_a, **_k):
            return None

    app = Flask("draft-flag")
    with app.test_request_context("/"):
        result = direct_host.run(
            Adapter(), Sessions(), "owner", "handle", "sid", "call", "consult",
            "Open a ticket", "item", 1, "began", draft=True)
    assert seen["draft"] is True and seen["context"] is False
    assert seen["worker"] != threading.current_thread().name
    assert seen["refused"] is True
    assert result["outcome"] == "done"


def test_cos_draft_flag_is_on_the_binding_inside_her_turn_thread():
    import sys
    import threading
    import types
    from core.pending_actions.draft import drafting_now
    # Her module loads the contract package. This check does not validate a schema.
    if "jsonschema" not in sys.modules:
        jsonschema = types.ModuleType("jsonschema")

        class Draft202012Validator:
            FORMAT_CHECKER = None

            def __init__(self, *_a, **_k):
                return None

        jsonschema.Draft202012Validator = Draft202012Validator
        sys.modules["jsonschema"] = jsonschema
    if "referencing" not in sys.modules:
        referencing = types.ModuleType("referencing")

        class Registry:
            def with_resources(self, *_a, **_k):
                return self

        class Resource:
            @staticmethod
            def from_contents(doc):
                return doc

        referencing.Registry = Registry
        referencing.Resource = Resource
        sys.modules["referencing"] = referencing
    from domains.cos.direct_voice import ChiefOfStaff
    seen = {}
    host = ChiefOfStaff.__new__(ChiefOfStaff)
    host._files = lambda: None
    host._request_binding = lambda: {"origin": "owner"}

    def owner_turn(text, conversation=None, request_id=None, on_dispatch=None, binding=None):
        seen["draft"] = binding.get("draft")
        seen["context"] = drafting_now()
        seen["worker"] = threading.current_thread().name
        if binding.get("draft"):
            mark_turn("turn-draft")
        seen["write"] = refused("cos_tasks", "repository_save", turn_id="turn-draft")
        seen["native"] = refused("exec", None, turn_id="turn-draft")

        class Result:
            operation = {}
            reply = "Proposed."
            output_limit_reached = False
            turn_id = "t"

        return Result()

    host._owner_turn = owner_turn
    host._process = None
    answer = host.typed_turn(
        "conv", "owner", "12345678-1234-5678-1234-567812345678", 1, "consult",
        "Open a ticket", item="t1", draft=True)
    assert seen["draft"] is True and seen["context"] is False
    assert seen["worker"].startswith("cos-voice-turn")
    assert seen["write"] is True and seen["native"] is False
    assert answer["outcome"] == "done"


def test_native_write_and_exec_are_not_stopped_by_the_draft_guard():
    plugin = (ROOT / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()
    assert "a native call runs, reported or not (Q1)" in plugin       # but for a skills folder and a background review
    native = plugin.split("if (NATIVE.has(name)", 1)[1].split("return undefined;", 1)[0]
    assert "await " not in native
    listener = (ROOT / "domains/cos/tool_listener.py").read_text()
    native_route = listener.split("def native()", 1)[1].split("def call(", 1)[0]
    assert "draft_refused" not in native_route


def test_spec_keeps_the_review_notes():
    text = (ROOT / "docs/specs/spec_770_approval_and_send_now_2026-12-03.md").read_text()
    assert "noun phrase, with no verb" in text or "three words or fewer" in text
    assert "not saved until he approves" in text
    assert "title and an outline" in text
    assert "4,000 characters" in text
    assert "Slice 3, Send now, is built (corrected 23 December 2026" in text
    assert "MINIMOI_MC_VOICE_PATH=direct" in text
    assert "not recognised" in text
    assert "does not cover native write, edit, or exec" in text
    assert "Master Craftsman sends messages to those agents" in text
