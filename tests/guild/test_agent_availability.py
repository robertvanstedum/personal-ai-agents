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


def test_the_thread_route_reads_the_same_record_as_the_ledger_route(tmp_path, monkeypatch):
    """Pillar 3 finding F4: an agent recorded at its usage limit showed as connected on a work thread and was asked."""
    import json
    from types import SimpleNamespace
    from minimoi_portal.guild_ui import work_threads as wt
    (tmp_path / "availability.json").write_text(json.dumps(
        {"agents": {"codex": {"until": "2999-01-01T00:00:00Z", "why": "usage limit"}}}))
    monkeypatch.setattr(wt.release, "refusal", lambda who: "")
    svc = SimpleNamespace(root=str(tmp_path), listening=lambda who: True, scrub=lambda t: t)
    states = {p["participant"]: p["state"] for p in wt.presence(svc)}
    assert states["codex"] == "cannot take work until 01 Jan 00:00 UTC (usage limit)"
    assert states["claude-code"] == "connected"
    made = wt.ask(svc, {"id": "c1"}, {"text": "Ask Codex to check the export."}, "n1", ["codex"])
    assert made[0]["ok"] is False and made[0]["request_id"] is None
    assert "cannot take work until 01 Jan 00:00 UTC (usage limit), so nothing was sent to it" in made[0]["error"]
