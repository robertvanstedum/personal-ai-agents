"""A page and two portal processes race for one waiting message on a real Postgres: it is sent once (issue 1064;
specs/in-flight-notes.md, section 17). The real ledger, sender, routes and turn path; a fake runtime, no model call.

Same rules as test_mc_turn_queue_postgres.py: skipped unless GUILD_FLOOR_TEST_DATABASE_URL names a disposable test
database; every row belongs to a ``test-ledger-<random>`` principal. A skip here is not acceptance.
"""
from __future__ import annotations

import threading

import pytest

from minimoi_portal.guild_ui import mc_queue_send as mqs

from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401  (pytest fixtures)
from test_mc_queue_send import Clock, _setup
from test_mc_streaming import _fresh_dispatch_state  # noqa: F401  (pytest fixture)
from test_mc_turn_queue_postgres import URL, _sql, admit, enqueue, ledger, migrated, owner, states  # noqa: F401
from test_mc_turn_queue_routes import _dispatch, _queue
from test_mc_turns import FakeRuntime, _keep

pytestmark = pytest.mark.skipif(not URL, reason="GUILD_FLOOR_TEST_DATABASE_URL is not set")


def _can(heads):
    return [(h["entry"]["id"], h["can"], [r["id"] for r in h["rest"]]) for h in heads]


def test_the_senders_look_is_one_statement_and_agrees_with_the_claim(owner):
    statements, connections = [], []

    def connect(url):
        import psycopg2

        class Cursor(psycopg2.extensions.cursor):
            def execute(self, query, args=None):
                statements.append(query)
                return super().execute(query, args)
        connections.append(1)
        return psycopg2.connect(url, connect_timeout=4, cursor_factory=Cursor)
    looking, led = ledger(connect=connect), ledger()
    assert looking.waiting_heads(owner) == []
    a, b = enqueue(led, owner), enqueue(led, owner)
    ids = [a.entry["id"], b.entry["id"]]
    assert _can(looking.waiting_heads(owner)) == [(ids[0], "ready", [ids[1]])]
    got = led.claim_queued(owner, ids[0])
    assert _can(looking.waiting_heads(owner)) == [(ids[1], "busy", [])]
    led.finish(got.claim, "failed", {"status": "failed"})
    assert _can(looking.waiting_heads(owner)) == [(ids[1], "paused", [])] and led.claim_queued(owner, ids[1]).result == "paused"
    led.continue_after(owner, ids[0])
    assert _can(looking.waiting_heads(owner)) == [(ids[1], "ready", [])]
    assert len(statements) == len(connections) == 5


def test_a_turn_running_at_a_restart_pauses_its_chat_and_is_never_read_as_running_for_ever(owner):
    """The look changes nothing, so an abandoned claim stays claimed until someone decides; it must not hold the line."""
    led = ledger()
    admit(led, owner)
    b = enqueue(led, owner)
    _sql("UPDATE guild.mc_turn_ledger SET lease_until = now() - interval '1 second' WHERE principal = %s AND state = 'claimed'",
         (owner,))
    assert _can(led.waiting_heads(owner)) == [(b.entry["id"], "paused", [])]
    assert states(owner) == ["claimed", "queued"]
    assert led.claim_queued(owner, b.entry["id"]).result == "paused" and states(owner) == ["unknown", "queued"]


def test_the_ledger_says_when_something_begins_to_wait_after_it_is_recorded(owner):
    led, seen = ledger(), []
    led.on_waiting = lambda: seen.append(states(owner))
    a = enqueue(led, owner)
    got = led.claim_queued(owner, a.entry["id"])
    led.requeue(got.claim)
    got = led.claim_queued(owner, a.entry["id"])
    led.finish(got.claim, "failed", {"status": "failed"})
    led.retry_after(owner, a.entry["id"])
    assert seen == [["queued"]] * 3
    led.on_waiting = lambda: 1 / 0
    assert enqueue(led, owner).result == "queued"              # a sender that fails never fails the owner's message


def test_a_page_and_two_processes_send_it_once(floored, owner):
    from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger
    h = _setup(floored, FakeRuntime(), TurnLedger(lambda: URL, worker="page"))
    try:
        for round_ in range(5):
            lid = _queue(h.client, h.token, _keep(h.client, h.token, f"round {round_}")["request_id"]).get_json()["ledger_id"]
            jobs, clock = [], Clock()
            for _ in range(2):
                s = mqs.Sender(app=h.app, mount=h.mount, services=h.services, principal=h.principal, clock=clock, spawn=jobs.append)
                s.run_once()
                clock.now += mqs.GRACE_S
                assert s.run_once() == "sending"
            page = h.app.test_client()
            with h.client.session_transaction() as mine, page.session_transaction() as theirs:
                theirs.update(mine)
            jobs.append(lambda: _dispatch(page, h.token, lid))
            gate = threading.Barrier(3)
            threads = [threading.Thread(target=lambda j=j: (gate.wait(), j())) for j in jobs]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            assert len(h.runtime.sent) == round_ + 1
            assert _sql("SELECT state, claim_generation FROM guild.mc_turn_ledger WHERE id = %s", (lid,)) == [("answered", 1)]
    finally:
        _sql("DELETE FROM guild.mc_turn_barrier WHERE principal = %s", (h.principal,))
        _sql("DELETE FROM guild.mc_turn_ledger WHERE principal = %s", (h.principal,))


def test_the_line_takes_the_same_forwarded_email_once(owner):
    """What mc_mail_in.py relies on after a stop: the same ids find the same entry, waiting or answered."""
    from uuid import uuid4
    line, key = ledger(), str(uuid4())
    ask = dict(principal=owner, conversation_id="c-mail", note_request_id=key, turn_request_id=key, attachment_ids=["d-1"])
    first = line.enqueue(**ask)
    assert line.enqueue(**ask).entry["id"] == first.entry["id"]
    line.finish(line.claim_queued(owner, first.entry["id"]).claim, "answered", {"status": "answered"})
    assert line.enqueue(**ask).result == "done"
