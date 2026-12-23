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
