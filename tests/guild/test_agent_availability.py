"""An agent recorded as unable to take work is never sent a request, and Master Craftsman is told who is (chain break 16)."""
import json
from datetime import datetime, timezone

from minimoi_portal.guild_ui import agent_availability as A

NAMES = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok"}
NOW = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)


def record(tmp_path, agents):
    (tmp_path / A.FILE).write_text(json.dumps({"agents": agents}))


def test_an_agent_at_its_limit_is_refused_with_who_can_take_it(tmp_path):
    record(tmp_path, {"codex": {"until": "2026-12-11T08:17:00Z", "why": "usage limit"}})
    words = A.refusal("codex", str(tmp_path), NAMES, NOW)
    assert "Codex cannot take work until 11 Dec 08:17 UTC (usage limit)" in words and "Claude Code, Grok" in words
    assert A.refusal("claude-code", str(tmp_path), NAMES, NOW) == ""
    text, ident = A.status_line(str(tmp_path), NAMES, NOW)
    assert "Codex until 11 Dec 08:17 UTC" in text and ident == "availability:codex=11 Dec 08:17 UTC"


def test_a_passed_time_a_missing_or_broken_file_blocks_nobody(tmp_path):
    record(tmp_path, {"codex": {"until": "2026-12-09T07:00:00Z"}, "Bad Name!": {"until": "2030-01-01T00:00:00Z"}})
    assert A.unavailable(str(tmp_path), NOW) == {}
    (tmp_path / A.FILE).write_text("{broken")
    assert A.unavailable(str(tmp_path), NOW) == {} and A.status_line(str(tmp_path), NAMES, NOW) == ("", "")
    assert A.unavailable(str(tmp_path / "none"), NOW) == {}
