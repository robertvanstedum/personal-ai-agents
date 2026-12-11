"""A delegated job nothing has picked up is not shown as running (11 Dec 2026), and says why when the runner is silent."""
from datetime import datetime, timedelta, timezone

from core.mc_delegation_dispatcher.relay import DelegationRelay
from minimoi_portal.guild_ui import jobs

NOW = datetime(2026, 12, 11, 16, 0, tzinfo=timezone.utc)


class Store:
    sweeps = False

    def __init__(self, state="queued", quiet=16 * 60, fail=False):
        self.state, self.quiet, self.fail = state, quiet, fail

    def by_job(self, job_id):
        running = self.state == "running"
        return {"state": self.state, "actor": "claude-code", "now": NOW, "created_at": NOW, "started_at": NOW if running else None,
                "finished_at": None, "heartbeat_at": None, "deadline": NOW + timedelta(minutes=30),
                "lease_until": NOW + timedelta(seconds=60) if running else None, "result_detail": None, "output_text": None}

    def runner_contacts(self):
        if self.fail:
            raise OSError("down")
        return [{"runner_id": "mac-1", "now": NOW, "seen_at": NOW - timedelta(seconds=self.quiet),
                 "capabilities": {"cost_enforced_actors": ["claude-code", "codex"]}},
                {"runner_id": "vps", "now": NOW, "seen_at": NOW, "capabilities": ["actor:fakework"]}]


def status(**kwargs):
    return DelegationRelay(Store(**kwargs), ref_for=lambda r: "f").status("j")[1]


def test_a_queued_job_says_it_waits_and_since_when_the_runner_is_silent():
    assert status()["waiting"] == {"runner_away": True, "runner_silent_since": (NOW - timedelta(minutes=16)).timestamp()}
    there = {"runner_away": False, "runner_silent_since": None}
    assert status(quiet=20)["waiting"] == there
    assert status(fail=True)["waiting"] == there                                    # claims nothing it cannot read
    assert status(state="running")["waiting"] is None


def view(waiting):
    now = NOW.timestamp()
    manager = jobs.JobManager.__new__(jobs.JobManager)
    manager.clock = lambda: now
    return manager.view({"id": "j", "conversation_id": "c", "state": "running", "t_running": now - 60, "waiting": waiting,
                         "deadline_s": 1800})


def test_the_card_words():
    since = (NOW - timedelta(minutes=16)).timestamp()
    silent = view({"runner_away": True, "runner_silent_since": since})
    assert silent["waiting"] and silent["message"].startswith("Your Mac can't be reached (last heard 09:44 CST), so this "
                                                              "job can't start now. It is queued.")
    assert "within 30 minutes" in silent["message"] and "hotspot" in silent["message"]
    assert view({"runner_away": False, "runner_silent_since": None})["message"] == jobs.MESSAGES["waiting_runner"]
    running = view(None)
    assert not running["waiting"] and running["message"] == jobs.MESSAGES["running"]
