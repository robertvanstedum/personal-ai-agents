"""011+012+013+014 pair concurrency on a disposable Postgres. Never a deployed DSN."""
import os
from pathlib import Path

import pytest

from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger, LedgerUnavailable
from minimoi_portal.guild_ui.services import _turn_ledger

SQL = Path(__file__).resolve().parents[3] / "minimoi_portal/guild_ui/sql"
URL = os.environ.get("GUILD_FLOOR_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="GUILD_FLOOR_TEST_DATABASE_URL is not set")


def test_two_typed_claims_and_fail_closed_writer(monkeypatch):
    import psycopg2
    conn = psycopg2.connect(URL, connect_timeout=4)
    conn.autocommit = True

    def sql(statement, args=None):
        with conn.cursor() as cur:
            cur.execute(statement, args)
            return cur.fetchall() if cur.description else None

    sql("CREATE SCHEMA IF NOT EXISTS guild")
    for name in ("007_mc_turn_ledger.sql", "009_mc_lead_review_lane.sql",
                 "011_split_admission.sql", "012_pause_per_chat.sql", "013_chat_pair_on_split.sql"):
        sql((SQL / name).read_text())
    for key, value in dict(MINIMOI_SPLIT_ADMISSION="1", MC_RELAY_CHAT_PAIR="1", MINIMOI_ROLE="standby",
                           MINIMOI_ENV="staging", MC_HELPER_RETURN="1", MINIMOI_MC_TOOLS_ENV="dev",
                           PARTNERSHIP_ENVIRONMENT="dev").items():
        monkeypatch.setenv(key, value)
    ledger = _turn_ledger(lambda: URL, None)
    assert ledger.pair
    owner = "pair-on-split"

    def turn(cid, key):
        return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-" + key)

    first = ledger.admit(**turn("chat-a", "a1"))
    assert first.result == "claimed"
    assert ledger.admit(**turn("chat-z", "z1")).result == "busy"
    sql("BEGIN")
    try:
        sql("SET LOCAL minimoi.admission='chat_pair_v1'")
        with pytest.raises(psycopg2.errors.UniqueViolation) as denied:
            sql("INSERT INTO guild.mc_turn_ledger "
                "(principal, conversation_id, note_request_id, turn_request_id, kind, state, claim_token, lease_until) "
                "VALUES (%s,'chat-z','z-blocked','z-blocked','typed','claimed','tok',now()+interval '1 minute')",
                (owner,))
        assert denied.value.diag.constraint_name == "mc_one_class_claim"
    finally:
        sql("ROLLBACK")
    assert ledger.finish(first.claim, "answered")
    sql((SQL / "014_pair_drop_class_claim.sql").read_text())
    first = ledger.admit(**turn("chat-a", "a2"))
    second = ledger.admit(**turn("chat-z", "z2"))
    assert first.result == "claimed" and second.result == "claimed"
    assert ledger.admit(**turn("chat-c", "c1")).result == "busy"
    sql("BEGIN")
    try:
        sql("SET LOCAL minimoi.admission='chat_pair_v1'")
        with pytest.raises(psycopg2.errors.UniqueViolation):
            sql("INSERT INTO guild.mc_turn_ledger "
                "(principal, conversation_id, note_request_id, turn_request_id, kind, state, claim_token, lease_until) "
                "VALUES (%s,'chat-voice','v1','v1','voice','claimed','tok',now()+interval '1 minute')",
                (owner,))
    finally:
        sql("ROLLBACK")
    assert ledger.finish(first.claim, "answered")
    assert ledger.finish(second.claim, "answered")
    review = ledger.admit_service_review(principal=owner, conversation_id="chat-a",
                                         source_note_request_id="a1",
                                         operation_id="OB-wake-" + "a" * 40)
    assert review.result == "claimed"
    assert ledger.admit(**turn("chat-z", "after-review")).result == "busy"
    assert ledger.finish(review.claim, "not_sent")
    sql("BEGIN")
    try:
        sql("RESET minimoi.admission")
        with pytest.raises(psycopg2.errors.RaiseException):
            sql("INSERT INTO guild.mc_turn_ledger "
                "(principal, conversation_id, note_request_id, turn_request_id, kind, state) "
                "VALUES (%s,'legacy','n','t','typed','queued')", (owner,))
    finally:
        sql("ROLLBACK")
    sql("BEGIN")
    try:
        sql("SET LOCAL minimoi.admission='unsplit'")
        with pytest.raises(psycopg2.errors.RaiseException):
            sql("INSERT INTO guild.mc_turn_ledger "
                "(principal, conversation_id, note_request_id, turn_request_id, kind, state) "
                "VALUES (%s,'legacy','n2','t2','typed','queued')", (owner,))
    finally:
        sql("ROLLBACK")
    sql("BEGIN")
    sql("SET LOCAL minimoi.admission='split_v1'")
    sql("INSERT INTO guild.mc_turn_ledger "
        "(principal, conversation_id, note_request_id, turn_request_id, kind, state) "
        "VALUES (%s,'legacy','n3','t3','typed','queued')", (owner,))
    sql("COMMIT")
    with pytest.raises(LedgerUnavailable):
        TurnLedger(lambda: URL).status(owner)
    conn.close()


def test_held_lines_are_answered_together_on_the_split_and_pair_schema(monkeypatch):
    """Staging runs split admission and the chat pair (011 to 014). Migration 015 adds the state 'joined' on top:
    a turn takes the held lines that follow it in its own chat, and the other chat's turn still runs beside it."""
    import psycopg2
    conn = psycopg2.connect(URL, connect_timeout=4)
    conn.autocommit = True

    def sql(statement, args=None):
        with conn.cursor() as cur:
            cur.execute(statement, args)
            return cur.fetchall() if cur.description else None

    if not sql("SELECT 1 FROM pg_indexes WHERE schemaname = 'guild' AND indexname = 'mc_pair_first'"):
        sql("CREATE SCHEMA IF NOT EXISTS guild")
        for name in ("007_mc_turn_ledger.sql", "009_mc_lead_review_lane.sql", "011_split_admission.sql",
                     "012_pause_per_chat.sql", "013_chat_pair_on_split.sql", "014_pair_drop_class_claim.sql"):
            sql((SQL / name).read_text())
    sql((SQL / "015_joined_lines.sql").read_text())
    sql((SQL / "015_joined_lines.sql").read_text())                            # repeatable
    for key, value in dict(MINIMOI_SPLIT_ADMISSION="1", MC_RELAY_CHAT_PAIR="1", MINIMOI_ROLE="standby",
                           MINIMOI_ENV="staging", MC_HELPER_RETURN="1", MINIMOI_MC_TOOLS_ENV="dev",
                           PARTNERSHIP_ENVIRONMENT="dev").items():
        monkeypatch.setenv(key, value)
    ledger = _turn_ledger(lambda: URL, None)
    assert ledger.pair and ledger.split
    owner = "held-on-pair"
    sql("SET minimoi.admission = 'chat_pair_v1'")
    sql("DELETE FROM guild.mc_turn_ledger WHERE principal = %s", (owner,))

    def turn(cid, key):
        return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-" + key)

    def states():
        return [r[0] for r in sql("SELECT state FROM guild.mc_turn_ledger WHERE principal = %s ORDER BY id", (owner,))]

    try:
        running = ledger.admit(**turn("chat-a", "held-a1"))
        assert running.result == "claimed"
        held = [ledger.enqueue(**turn("chat-a", key)) for key in ("held-a2", "held-a3", "held-a4")]
        assert [h.result for h in held] == ["queued"] * 3
        beside = ledger.admit(**turn("chat-z", "held-z1"))                          # the pair's second place
        assert beside.result == "claimed"
        assert ledger.finish(running.claim, "answered")
        got = ledger.claim_queued(owner, held[0].entry["id"], together=[held[1].entry["id"], held[2].entry["id"]])
        assert got.result == "claimed"
        assert states() == ["answered", "claimed", "joined", "joined", "claimed"]
        assert got.entry["outcome"]["lines"] == ["held-a2", "held-a3", "held-a4"]
        slots = sql("SELECT state, pair_slot FROM guild.mc_turn_ledger WHERE principal = %s ORDER BY id", (owner,))
        assert [s for st, s in slots if st == "joined"] == [None, None]         # a joined line holds no place
        assert sorted(s for st, s in slots if st == "claimed") == [1, 2]
        assert ledger.claim_queued(owner, held[1].entry["id"]).result == "gone"  # never sent a second time
        assert ledger.finish(got.claim, "answered") and ledger.finish(beside.claim, "answered")
        assert ledger.admit(**turn("chat-a", "held-a5")).result == "claimed"         # the joined lines block nothing
    finally:
        sql("DELETE FROM guild.mc_turn_ledger WHERE principal = %s", (owner,))
        conn.close()


@pytest.mark.parametrize("others", [0, 1, 5])
def test_send_now_stops_and_follows_its_own_chat_whatever_waits_elsewhere(monkeypatch, others):
    """specs/in-flight-notes.md, section 16, on the staging schema (011 to 014) with the chat pair on."""
    import psycopg2
    from minimoi_portal.guild_ui.mc import send_now, streaming
    conn = psycopg2.connect(URL, connect_timeout=4)
    conn.autocommit = True
    owner = f"send-now-pair-{others}"

    def sql(statement, args=None):
        with conn.cursor() as cur:
            cur.execute(statement, args)
            return cur.fetchall() if cur.description else None

    if not sql("SELECT 1 FROM pg_indexes WHERE schemaname = 'guild' AND indexname = 'mc_pair_first'"):
        sql("CREATE SCHEMA IF NOT EXISTS guild")
        for name in ("007_mc_turn_ledger.sql", "009_mc_lead_review_lane.sql", "011_split_admission.sql",
                     "012_pause_per_chat.sql", "013_chat_pair_on_split.sql", "014_pair_drop_class_claim.sql"):
            sql((SQL / name).read_text())
    ledger = TurnLedger(lambda: URL, split=True, pair=True)
    sql("SET minimoi.admission = 'chat_pair_v1'")

    def turn(cid, key):
        key = f"{owner}-{key}"
        return dict(principal=owner, conversation_id=cid, note_request_id=key, turn_request_id="turn-" + key)

    try:
        running = ledger.admit(**turn("here", "running"))
        elsewhere = [ledger.enqueue(**turn(f"other-{i}", f"other-{i}")) for i in range(others)]
        if others:
            elsewhere.append(ledger.enqueue(**turn("other-0", "second")))     # two lines of one chat: their order holds
        earlier = ledger.enqueue(**turn("here", "earlier"))
        now = ledger.enqueue(**turn("here", "now"), send_now=True)
        stops = []
        run = type("Run", (), {"stop": lambda self, interrupt=False: stops.append(interrupt)})()
        monkeypatch.setattr(streaming.RUNS, "for_claim",
                            lambda who, lid: run if (who, lid) == (owner, running.entry["id"]) else None)
        assert now.position == 1
        assert "Stop requested" in send_now.request_stop(now.entry, now.position) and stops == [True]
        order = [e["id"] for e in ledger.status(owner)["queued"]]
        assert [i for i in order if i in {e.entry["id"] for e in elsewhere}] == [e.entry["id"] for e in elsewhere]
        assert ledger.finish(running.claim, "cancelled", {"status": "stopped", "reason": "owner_stop_acknowledged"})
        assert ledger.status(owner, conversation_id="here")["ready_id"] == now.entry["id"]
        assert ledger.claim_queued(owner, earlier.entry["id"]).result == "not_next"
        got = ledger.claim_queued(owner, now.entry["id"])
        assert got.result == "claimed"
        for row in elsewhere:                                                 # the second place serves them meanwhile
            other = ledger.claim_queued(owner, row.entry["id"])
            assert other.result == "claimed" and ledger.finish(other.claim, "answered")
        assert ledger.finish(got.claim, "answered")
        assert ledger.claim_queued(owner, earlier.entry["id"]).result == "claimed"
    finally:
        sql("DELETE FROM guild.mc_turn_ledger WHERE principal = %s", (owner,))
        conn.close()
