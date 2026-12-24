"""Run only in a newly created local test database. Never use a deployed DSN."""
import os
from pathlib import Path

import pytest

from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger, LedgerUnavailable

ROOT = os.environ.get("PROBE_ROOT")
SQL = Path(__file__).resolve().parents[3] / "minimoi_portal/guild_ui/sql"


@pytest.mark.skipif(not ROOT, reason="disposable #388 Unix socket required")
def test_review_and_interactive_admission(tmp_path, monkeypatch):
    import psycopg2
    assert Path(ROOT).is_absolute() and (Path(ROOT) / "data/PG_VERSION").exists()
    url = f"host={ROOT} dbname=postgres"
    conn = psycopg2.connect(url)
    conn.autocommit = True

    def sql(statement):
        with conn.cursor() as cur:
            cur.execute(statement)
            return cur.fetchall() if cur.description else None

    try:
        assert Path(sql("SHOW data_directory")[0][0]).resolve() == (Path(ROOT) / "data").resolve()
        sql("CREATE SCHEMA guild")
        for file in ("001_floor_b1.sql", "002_board.sql", "003_media.sql", "004_board_place.sql",
                     "005_board_size.sql", "006_agent_reply_size.sql", "007_mc_turn_ledger.sql", "009_mc_lead_review_lane.sql",
                     "012_pause_per_chat.sql"):
            sql((SQL / file).read_text())
        up = (SQL / "011_split_admission.sql").read_text()
        down = (SQL / "011_split_admission_down.sql").read_text()
        legacy = TurnLedger(lambda: url)
        from minimoi_portal.guild_ui.services import _turn_ledger
        for key, value in dict(MINIMOI_SPLIT_ADMISSION="1", MINIMOI_ROLE="standby",
                               MINIMOI_ENV="staging", PARTNERSHIP_ENVIRONMENT="dev",
                               MC_HELPER_RETURN="1", MINIMOI_MC_TOOLS_ENV="dev").items():
            monkeypatch.setenv(key, value)
        a, b = (_turn_ledger(lambda: url, None) for _ in range(2))
        assert a.split and b.split
        owner = "disposable"

        def turn(cid, key):
            return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-"+key)

        def review(ledger, cid, source, key):
            return ledger.admit_service_review(principal=owner, conversation_id=cid,
                source_note_request_id=source, operation_id="OB-wake-"+key*40)

        def refused(ddl):
            with pytest.raises(psycopg2.errors.RaiseException):
                sql(ddl)
            sql("ROLLBACK")

        with pytest.raises(LedgerUnavailable):
            b.status(owner)
        origin = legacy.admit(**turn("a", "origin"))
        refused(up)
        assert legacy.finish(origin.claim, "answered")
        sql("INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id, turn_request_id, kind, state) "
            "VALUES ('hist','c-hist','n-unknown','t-unknown','typed','unknown')")
        sql(up)
        sql((SQL / "012_pause_per_chat.sql").read_text())
        sql((SQL / "012_pause_per_chat.sql").read_text())  # repeatable
        with pytest.raises(LedgerUnavailable):
            legacy.admit(**turn("b", "stale"))
        # A durable wait takes no claim. Finish B before waking A.
        first = b.admit(**turn("b", "b1"))
        assert b.finish(first.claim, "answered")
        task = review(a, "a", "origin", "a")
        assert task.result == "claimed"
        assert review(b, "b", "b1", "b").result == "busy"
        assert a.admit(**turn("a", "same")).result == "busy"
        held = a.enqueue(**turn("a", "same"))
        assert a.claim_queued(owner, held.entry["id"]).result == "busy"
        # No eligible queue head. B can still start directly.
        second = b.admit(**turn("b", "b2"))
        assert second.result == "claimed"
        assert b.admit(**turn("c", "third")).result == "busy"
        snapshot = a.status(owner)
        assert snapshot["running"]["id"] == second.entry["id"]
        assert snapshot["reviewing"]["id"] == task.entry["id"]
        refused(down)
        assert b.finish(second.claim, "answered")
        assert not b.finish(second.claim, "answered")
        q1 = b.enqueue(**turn("b", "b3"))
        q2 = b.enqueue(**turn("b", "b4"), send_now=True)
        assert q2.position == 1                                     # Send now is next in its own chat
        assert b.claim_queued(owner, q1.entry["id"]).result == "not_next"
        for row in (q2, q1):
            claim = b.claim_queued(owner, row.entry["id"])
            assert claim.result == "claimed" and b.finish(claim.claim, "answered")
        assert a.finish(task.claim, "not_sent")
        claim = a.claim_queued(owner, held.entry["id"])
        assert a.finish(claim.claim, "answered")
        # Race real database connections. The losing request never gets a claim.
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        ready = Barrier(2)

        def compete(worker, chat):
            ready.wait(timeout=5)
            return worker.admit(**turn(chat, "race-" + chat))

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(compete, worker, cid) for worker, cid in ((a, "a"), (b, "b"))]
            outcomes = [f.result(timeout=8) for f in futures]
        assert sorted(r.result for r in outcomes) == ["busy", "claimed"]
        winner = next(r for r in outcomes if r.result == "claimed")
        # An independent low-level writer cannot bypass either uniqueness rule.
        for cid, kind, index in (("elsewhere", "voice", "mc_one_class_claim"),
                                 (winner.entry["conversation_id"], "lead_review", "mc_one_chat_claim")):
            sql("BEGIN")
            try:
                sql("SET LOCAL minimoi.admission='split_v1'")
                with pytest.raises(psycopg2.errors.UniqueViolation) as denied:
                    with conn.cursor() as cur:
                        cur.execute("INSERT INTO guild.mc_turn_ledger "
                                    "(principal, conversation_id, note_request_id, turn_request_id, kind, "
                                    "state, claim_token, lease_until) VALUES (%s,%s,'cross','cross',%s,"
                                    "'claimed','test',now()+interval '1 minute')", (owner, cid, kind))
                assert denied.value.diag.constraint_name == index
            finally:
                sql("ROLLBACK")
        assert a.finish(winner.claim, "answered")
        paused = a.admit(**turn("held-chat", "held-fail"))
        assert a.finish(paused.claim, "failed", {"failure_class": "runtime_error"})
        assert a.admit(**turn("held-chat", "held-again")).result == "paused"
        fresh = b.admit(**turn("fresh-chat", "fresh-ok"))
        assert fresh.result == "claimed"
        assert b.status(owner, conversation_id="fresh-chat")["pause"] is None
        assert b.status(owner, conversation_id="held-chat")["pause"]["ledger_id"] == paused.entry["id"]
        assert b.finish(fresh.claim, "answered")
        # Exercise the actual return host. The lane finishes not_sent. Only the
        # floor note can prove that A received a review after both B replies.
        from core.lead_wake.hosts import MCHost
        from minimoi_portal.guild_ui.conversations import ConversationStore
        from minimoi_portal.guild_ui.stores import FloorStores, Author, MASTER_CRAFTSMAN
        from minimoi_portal.guild_ui.api import _reply_key

        chats = ConversationStore(str(tmp_path), base_floor="split-test")
        left, _ = chats.create(owner, key="left-chat-12345")
        right, _ = chats.create(owner, key="right-chat-1234")
        assert left["id"] != right["id"]
        floor = FloorStores(lambda: url)
        left_notes = floor.for_floor(left["notes_floor"])
        right_notes = floor.for_floor(right["notes_floor"])
        author = Author(owner, "owner", "Test")
        source = "note-source-123"
        left_notes.add_note(source, "Review the revision when available.", author)
        source_claim = a.admit(**turn(left["id"], source))
        assert a.finish(source_claim.claim, "answered")
        host = MCHost(conversations=chats, floor=floor, ledger=a, principal=owner,
                      environment="dev", access=lambda p: p == owner)
        packet = dict(lead="mc", principal=owner, environment="dev", data_scope="personal",
                      source_ref=dict(store="mc-floor", id=left["id"] + ":" + source, position=1),
                      id="consult:OB-publish-" + "c"*40, text="Revision reviewed.")

        def answer_b(key):
            right_notes.add_note(key, "Check staging.", author)
            admission = b.admit(**turn(right["id"], key))
            assert admission.result == "claimed"
            reply = _reply_key(key)
            right_notes.add_note(reply, "Staging checked.", MASTER_CRAFTSMAN)
            saved = right_notes.get_note(reply)
            assert b.finish(admission.claim, "answered", {"reply_note_id": saved["id"]})
            assert not left_notes.get_note(reply)
            return saved["id"]

        first_id = answer_b("note-first-123")
        with host.lane("op", packet) as lane:
            assert lane and not host.read(packet)
            assert answer_b("note-second-123") != first_id
            lane.check()
            host.write(packet)
            host.write(packet)
            assert host.read(packet)
        assert not right_notes.get_note(packet["id"])
        assert sql("SELECT count(*) FROM guild.floor_messages WHERE request_id='consult:OB-publish-" +
                   "c"*40 + "'") == [(1,)]
        # A later expiry must only cancel dependents in the same chat.
        a.enqueue(**turn("a", "old"))
        a.enqueue(**turn("a", "dependent"))
        b.enqueue(**turn("b", "independent"))
        sql("BEGIN; SET LOCAL minimoi.admission='split_v1'; UPDATE guild.mc_turn_ledger "
            "SET queued_at=now()-interval '2 days' WHERE note_request_id='old'; COMMIT")
        assert [r["note_request_id"] for r in a.status(owner)["queued"]] == ["independent"]
        sql(down)
        assert legacy.status(owner)["queued"][0]["note_request_id"] == "independent"
        with pytest.raises(LedgerUnavailable):
            b.status(owner)
    finally:
        conn.close()
