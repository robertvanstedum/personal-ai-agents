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
    with pytest.raises(LedgerUnavailable):
        ledger.admit(**turn("chat-z", "z1"))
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
