"""Could a delegated job start now (11 Dec 2026), and the words for no."""
from datetime import datetime, timedelta, timezone

from core.mc_delegation_dispatcher import reach
from core.mc_tools.build_brief import MINUTES
from minimoi_portal.guild_ui import jobs

NOW = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)


def row(quiet, capabilities):
    return {"runner_id": "r", "now": NOW, "seen_at": NOW - timedelta(seconds=quiet), "capabilities": capabilities}


V1 = {"cost_enforced_actors": ["claude-code", "codex"]}


def test_two_minutes_without_a_call_means_it_cannot_start_now():
    assert reach.away([row(119, V1)], "claude-code") is None
    assert reach.away([row(121, V1)], "codex") == {"since": (NOW - timedelta(seconds=121)).timestamp()}
    assert reach.away([row(600, V1), row(5, V1)], "codex") is None                   # a spare does the work
    assert reach.away([row(600, V1), row(5, ["actor:fakework"])], "codex") is not None
    # a version 2 host calls in but never claims a job the portal starts (no route), so it does not count
    assert reach.away([row(5, ["actor:claude-code"])], "claude-code") == {"since": None}
    assert reach.away([row(600, V1), row(5, ["actor:claude-code"])], "claude-code") is not None
    assert reach.away([], "claude-code") == {"since": None}


def test_the_words():
    said = reach.line({"since": (NOW - timedelta(minutes=23)).timestamp()}, NOW.timestamp())
    assert said == "Your Mac can't be reached (last heard 09:37 CST), so this job can't start now."
    assert reach.line({"since": None}, 0).startswith("Your Mac can't be reached (no runner has been heard from)")


def test_the_waiting_limits_are_the_job_managers_own():
    assert reach.RESEARCH_MINUTES * 60 == jobs.Limits().deadline_s
    assert reach.BUILD_MINUTES * 60 == jobs.BUILD_DEADLINE_S and reach.BUILD_MINUTES == MINUTES
