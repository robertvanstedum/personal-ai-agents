"""Operations names a Dev room connector that is loaded and not running."""
from minimoi_portal.guild_ui.room_connectors import rows_from_launchctl


LIST = """\
PID\tStatus\tLabel
1834\t0\tai.minimoi.runtime.dev
-\t78\tai.minimoi.rooms-managed.claude-code
1829\t0\tai.minimoi.rooms-managed.codex
-\t78\tai.minimoi.rooms-managed.mc
1865\t0\tai.minimoi.production.rooms.claude-code.connection
"""


def test_a_loaded_connector_with_no_process_is_down():
    rows = {row["label"]: row for row in rows_from_launchctl(LIST)}
    assert rows["Claude Code"]["state"] == "down"
    assert rows["Claude Code"]["detail"] == "exit 78"
    assert rows["Master Craftsman"]["state"] == "down"
    assert rows["Codex"]["state"] == "up"
    assert "production" not in rows


def test_a_host_without_these_jobs_shows_nothing():
    assert rows_from_launchctl("PID\tStatus\tLabel\n1\t0\tai.minimoi.runtime.dev\n") == []
