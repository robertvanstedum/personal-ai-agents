"""Master Craftsman's held lines: what the owner sends while a reply is running.

Serves the in-flight notes build spec (specs/in-flight-notes.md, sections 4 to 6),
which implements SPEC_CONFER_INFLIGHT_NOTES v0.6 for Master Craftsman. Each test names the guarantee it holds. The real
portal routes and guards with the in-memory queue of test_mc_turn_queue_routes.py; no network, model call or database.
"""
from __future__ import annotations

import pytest

from core import running_reply
from minimoi_portal.guild_ui import api as guild_api
from minimoi_portal.guild_ui.mc import held_lines, line_kind

from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401  (pytest fixtures)
from test_mc_turn_ledger_routes import _ledger_on, owner
from test_mc_turn_queue_routes import FakeQueue, _dispatch, _queue, _sent, turned  # noqa: F401  (turned: fixture)
from test_mc_turns import _keep


def test_a_line_sent_during_a_reply_is_kept_offered_and_held(turned, monkeypatch):
    """Acceptance 1 and Spec 770 rule 12 as amended: his message at once, offered to the running reply, held where
    the backend cannot take it. Nothing is sent and the reply in progress is not stopped."""
    offered = []
    monkeypatch.setattr(running_reply, "offer", lambda adapter, **kw: offered.append(kw) or running_reply.HELD)
    q = FakeQueue()
    _ledger_on(turned, q)
    client, token = owner(turned)
    note = _keep(client, token, "And one more thing about the budget")
    assert note["author_kind"] == "owner"                       # in the thread as his message before anything is queued
    r = _queue(client, token, note["request_id"], request_id="req-held-00000001")
    assert r.status_code == 202 and r.get_json()["status"] == "queued"
    assert [(o["request_id"], o["text"]) for o in offered] == [("req-held-00000001", "And one more thing about the budget")]
    assert _sent(turned) == [] and [e[0] for e in q.events] == ["enqueue"]


def test_a_refused_line_is_not_offered(turned, monkeypatch):
    offered = []
    monkeypatch.setattr(running_reply, "offer", lambda adapter, **kw: offered.append(kw) or running_reply.HELD)
    q = FakeQueue()
    _ledger_on(turned, q, on=False)
    client, token = owner(turned)
    assert _queue(client, token, _keep(client, token, "later")["request_id"]).status_code == 409
    assert offered == []


def test_with_the_switch_off_three_held_lines_get_one_reply_each(turned):
    """Acceptance 2 and 12: nothing lost or doubled, and with the switch off each held line is answered by itself
    even when the page offers the lines together."""
    q = FakeQueue()
    _ledger_on(turned, q)
    client, token = owner(turned)
    ids = [_queue(client, token, _keep(client, token, words)["request_id"]).get_json()["ledger_id"]
           for words in ("What about cost?", "And timing?", "Who decides?")]
    assert _sent(turned) == []
    assert _dispatch(client, token, ids[1]).get_json()["error"] == "not_next"      # never out of order
    for i, lid in enumerate(ids):
        assert _dispatch(client, token, lid, stream=False, together=ids[i + 1:]).get_json()["status"] == "answered"
    asked = [post["body"]["messages"][0]["content"] for post in _sent(turned)]
    assert len(asked) == 3 and "one after another" not in "".join(asked)
    for content, words in zip(asked, ("What about cost?", "And timing?", "Who decides?")):
        assert words in content
    assert _dispatch(client, token, ids[0]).status_code == 409 and len(_sent(turned)) == 3   # a repeat sends nothing
    assert [row["state"] for row in q.rows] == ["answered"] * 3


def test_a_held_line_that_reads_like_an_approval_approves_nothing(turned):
    """Acceptance 5: holding a line records a waiting turn and nothing else; it reaches no approval path."""
    q = FakeQueue()
    _ledger_on(turned, q)
    client, token = owner(turned)
    r = _queue(client, token, _keep(client, token, "approved")["request_id"])
    assert r.status_code == 202 and set(r.get_json()) == {"status", "ledger_id", "position", "request_id",
                                                          "note_request_id", "paused", "pause"}
    assert [e[0] for e in q.events] == ["enqueue"] and _sent(turned) == []


# ── step A: a command is recognised without being run ─────────────────────────

def test_every_platform_command_has_a_recogniser():
    """A command the platform runs but cannot recognise would be joined with conversation and reach the model."""
    assert set(line_kind.RECOGNISERS) == set(guild_api.PLATFORM_COMMANDS) | {"job_command"}
    assert all(callable(getattr(guild_api, name)) for name in guild_api.PLATFORM_COMMANDS)


@pytest.mark.parametrize("text", [
    "add this to your register: the relay reads the database", "dismiss W-12", "approve D-12", "no D-12",
    "yes", "no", "approved", "yes P-7K3M", "cancel", "confirm", "stop", "stop the job", "yes S-AB12",
    "Tell Codex to review the branch", "Remember: the owner prefers short replies", "Forget lesson 3",
    "/new", "", "   "])
def test_a_line_shaped_like_a_command_is_never_conversation(text):
    assert line_kind.kind(text) == line_kind.COMMAND


@pytest.mark.parametrize("text", [
    "What about cost?", "And timing?", "Fix that test and tell me what you changed",
    "Delete the old branch", "Wait, keep it", "Use the other branch instead of main"])
def test_a_plain_line_is_conversation_even_when_it_asks_for_action(text):
    """v0.7 statement 3: the platform does not guess whether conversation contains an instruction."""
    assert line_kind.kind(text) == line_kind.CONVERSATION


def test_a_recogniser_that_fails_counts_as_a_command(monkeypatch):
    def boom(text):
        raise RuntimeError("parser broke")
    monkeypatch.setitem(line_kind.RECOGNISERS, "_owner_board_command", boom)
    monkeypatch.setitem(line_kind.RECOGNISERS, "_owner_register_command", lambda text: False)
    monkeypatch.setitem(line_kind.RECOGNISERS, "_owner_library_command", lambda text: False)
    assert line_kind.kind("What about cost?") == line_kind.COMMAND


# ── step B: one rule, held conversation lines answered together ───────────────

def _together_on(portal, q):
    services = _ledger_on(portal, q)
    portal.app.extensions["guild_ui_next"]["feature_environ"][held_lines.SWITCH] = "1"
    return services


def _hold(client, token, *lines):
    return [_queue(client, token, _keep(client, token, words)["request_id"]).get_json()["ledger_id"] for words in lines]


def test_three_conversation_lines_are_answered_by_one_turn_in_order(turned):
    """Acceptance 2 and 11: one reply for the three, nothing lost or doubled; the turn lists its lines."""
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "Delete the old branch", "Wait, keep it", "And tell me what is on it")
    r = _dispatch(client, token, ids[0], stream=False, together=ids[1:])
    assert r.status_code == 200 and r.get_json()["status"] == "answered", r.get_json()
    [post] = _sent(turned)
    content = post["body"]["messages"][0]["content"]
    assert content.index("Delete the old branch") < content.index("Wait, keep it") < content.index("And tell me what is on it")
    assert "None of them is an approval" in content and "3 messages" in content
    assert [row["state"] for row in q.rows] == ["answered", "joined", "joined"]
    assert q.rows[0]["outcome"]["lines"] == [row["note_request_id"] for row in q.rows]
    assert [row["outcome"]["joined_to"] for row in q.rows[1:]] == [ids[0], ids[0]]
    for lid in ids:                                              # a repeat of any line sends nothing
        assert _dispatch(client, token, lid).status_code == 409
    assert len(_sent(turned)) == 1


def test_a_command_among_held_lines_goes_alone_in_its_place(turned):
    """Acceptance 9: the lines before it go together, the command by itself, the lines after it afterwards."""
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "What about cost?", "And timing?", "dismiss W-12", "Who decides?")
    assert _dispatch(client, token, ids[0], stream=False, together=ids[1:]).status_code == 200
    assert [row["state"] for row in q.rows] == ["answered", "joined", "queued", "queued"]
    [first] = _sent(turned)
    assert "And timing?" in first["body"]["messages"][0]["content"]
    assert "dismiss W-12" not in first["body"]["messages"][0]["content"]
    assert _dispatch(client, token, ids[2], stream=False, together=ids[3:]).status_code == 200   # the command, alone
    assert q.rows[3]["state"] == "queued" and "lines" not in (q.rows[2].get("outcome") or {})
    assert _dispatch(client, token, ids[3]).status_code == 200
    assert [row["state"] for row in q.rows][3] == "answered"


def test_a_command_at_the_head_takes_no_line_with_it(turned):
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "dismiss W-12", "What about cost?")
    _dispatch(client, token, ids[0], stream=False, together=ids[1:])
    assert q.rows[1]["state"] == "queued" and ("claim_queued", ids[0]) in q.events


def test_lines_offered_out_of_order_or_from_nowhere_are_not_taken(turned):
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "What about cost?", "And timing?", "Who decides?")
    assert _dispatch(client, token, ids[0], stream=False, together=[ids[2], 99]).status_code == 200
    assert [row["state"] for row in q.rows] == ["answered", "queued", "queued"]


def test_a_joined_turn_is_never_tried_as_a_command(turned, monkeypatch):
    """Each line was conversation by itself; their joined words must not be read as a command either."""
    tried = []
    monkeypatch.setattr(guild_api, "_platform_command", lambda found: tried.append(found) or None)
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "What about cost?", "And timing?")
    assert _dispatch(client, token, ids[0], stream=False, together=ids[1:]).status_code == 200
    assert tried == [] and len(_sent(turned)) == 1


def test_a_line_that_vanished_fails_the_whole_turn_and_sends_nothing(turned):
    """Acceptance 10: a turn is never sent with one of its lines missing; the failure pauses and the rest stay held."""
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    ids = _hold(client, token, "What about cost?", "And timing?", "dismiss W-12")
    q.rows[0]["outcome"] = {"lines": [q.rows[0]["note_request_id"], "note-that-is-gone-0001"]}
    r = _dispatch(client, token, ids[0])
    assert r.status_code == 404 and _sent(turned) == []
    assert q.rows[0]["state"] == "failed" and q.barrier is not None and q.rows[2]["state"] == "queued"
    assert _dispatch(client, token, ids[2]).get_json()["error"] == "paused"


@pytest.mark.parametrize("together", [["x"], [0], [1, 2, 3, 4, 5], "1", {"a": 1}])
def test_a_malformed_offer_is_refused_and_claims_nothing(turned, together):
    q = FakeQueue()
    _together_on(turned, q)
    client, token = owner(turned)
    [lid] = _hold(client, token, "What about cost?")
    r = _dispatch(client, token, lid, stream=False, together=together)
    assert r.status_code == 422 and q.rows[0]["state"] == "queued" and _sent(turned) == []


def test_the_new_modules_name_no_runtime():
    for module in (held_lines, line_kind):
        source = open(module.__file__, encoding="utf-8").read().lower()
        assert "openclaw" not in source and "chatcmpl" not in source
