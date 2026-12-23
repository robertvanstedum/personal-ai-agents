"""013 stacks pair indexes on 011. chat_pair_trial.sql must not be applied on split hosts (#967 e2e)."""
from pathlib import Path

SQL = Path(__file__).resolve().parents[3] / "minimoi_portal/guild_ui/sql"


def test_013_does_not_drain_unknown_or_barriers():
    text = (SQL / "013_chat_pair_on_split.sql").read_text()
    assert "chat_pair_trial.sql" in text
    assert "queued, unknown" in text.lower() or "Keep queued, unknown" in text
    assert "state = 'claimed'" in text
    assert "mc_pair_first" in text and "mc_pair_second" in text
    assert "chat_pair_v1" in text and "split_v1" in text
    assert "DELETE FROM guild.mc_turn_ledger" not in text
    assert "DELETE FROM guild.mc_turn_barrier" not in text
    trial = (SQL / "chat_pair_trial.sql").read_text()
    assert "Do not stack on 011" in trial


def test_014_drops_class_claim_and_fail_closes_missing_marker():
    text = (SQL / "014_pair_drop_class_claim.sql").read_text()
    assert "DROP INDEX IF EXISTS guild.mc_one_class_claim" in text
    assert "IS DISTINCT FROM 'split_v1'" in text
    assert "IS DISTINCT FROM 'chat_pair_v1'" in text
    assert "NOT IN" not in text
    assert "DELETE FROM guild.mc_turn_ledger" not in text
    assert "DELETE FROM guild.mc_turn_barrier" not in text
    assert "state = 'claimed'" in text
    assert "mc_pair_first" in text and "mc_one_chat_claim" in text
