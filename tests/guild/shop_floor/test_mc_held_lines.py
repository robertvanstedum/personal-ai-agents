"""Master Craftsman's held lines: what the owner sends while a reply is running.

Serves the in-flight notes build spec (specs/in-flight-notes.md, sections 3, 5 and 6),
which implements SPEC_CONFER_INFLIGHT_NOTES v0.6 for Master Craftsman. Each test names the guarantee it holds. The real
portal routes and guards with the in-memory queue of test_mc_turn_queue_routes.py; no network, model call or database.
"""
from __future__ import annotations

from core import running_reply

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


def test_three_held_lines_are_answered_in_order_once_each(turned):
    """Acceptance 2: nothing lost or doubled. On Master Craftsman each held line gets its own reply (section 5)."""
    q = FakeQueue()
    _ledger_on(turned, q)
    client, token = owner(turned)
    ids = [_queue(client, token, _keep(client, token, words)["request_id"]).get_json()["ledger_id"]
           for words in ("What about cost?", "And timing?", "Who decides?")]
    assert _sent(turned) == []
    assert _dispatch(client, token, ids[1]).get_json()["error"] == "not_next"      # never out of order
    for lid in ids:
        assert _dispatch(client, token, lid).get_json()["status"] == "answered"
    asked = [post["body"]["messages"][0]["content"] for post in _sent(turned)]
    assert len(asked) == 3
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
