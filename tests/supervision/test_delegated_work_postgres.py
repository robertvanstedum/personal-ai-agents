"""Store.delegated_work on a disposable PostgreSQL: live jobs first, then newest, old ended ones left out."""
from pathlib import Path
import sys
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.owner_waiting import agent_work  # noqa: E402
from core.supervision.store import Store  # noqa: E402


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class DelegatedWork(PostgresFixture, unittest.TestCase):
    migrations = ("core/mc_delegation_dispatcher/sql/001_delegations.sql",)

    def add(self, cur, job, state, hours, *, detail=None, lease=None):
        ended = state not in ("queued", "claimed", "running")
        cur.execute("""INSERT INTO guild.mc_delegations (request_id, job_id, principal_id, environment, actor, scope,
                repository, ref, brief, cost_cap_usd, deadline, state, runner_id, created_at, started_at, finished_at,
                lease_until, result_detail)
            VALUES (%s, %s, 'robert', 'dev', 'codex', 'build', 'r', 'f', %s, 1, now() + interval '1 hour', %s, 'mac-1',
                now() - make_interval(hours => %s), now() - make_interval(hours => %s),
                CASE WHEN %s THEN now() - make_interval(hours => %s) END,
                CASE WHEN %s::int IS NOT NULL THEN now() + make_interval(secs => %s) END, %s::jsonb)""",
                    (str(uuid.uuid4()), job, f"Title of {job}", state, hours, hours, ended, hours, lease, lease or 0, detail))

    def test_the_check_in_sees_a_quiet_runner_behind_the_background_services_and_not_a_busy_one(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_delegations, guild.mc_delegation_runners")
            self.add(cur, "job-live", "running", 5, lease=60)                       # held by mac-1
            cur.execute("""INSERT INTO guild.mc_delegation_runners (runner_id, state, capabilities, seen_at)
                VALUES ('mac-1', 'idle', '{"scopes": ["build"]}', now() - interval '40 minutes'),
                       ('mac-2', 'idle', '{"scopes": ["build"]}', now() - interval '50 minutes'),
                       ('v2', 'online', '["scope:build"]', now() - interval '60 minutes'), ('odd', 'idle', '{}', now())""")
            cur.executemany("""INSERT INTO guild.mc_delegation_runners (runner_id, state, capabilities, seen_at)
                VALUES (%s, 'serving', '[]', now())""", [(f"authority/{n}",) for n in range(6)])
        self.guard.commit()
        runners = Store(self.connect).delegations()["runners"]
        self.assertEqual([r["runner_id"] for r in runners if r["should_report"]], ["mac-2"])

    def test_a_job_heartbeat_is_the_runners_contact_and_a_lapsed_lease_no_longer_excuses_silence(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_delegations, guild.mc_delegation_runners")
            self.add(cur, "job-lapsed", "running", 5, lease=-60)                      # held by mac-1, lease ran out
            cur.execute("UPDATE guild.mc_delegations SET heartbeat_at = now() - interval '20 minutes'")
            cur.execute("""INSERT INTO guild.mc_delegation_runners (runner_id, state, capabilities, seen_at)
                VALUES ('mac-1', 'idle', '{"scopes": ["build"]}', now() - interval '3 hours')""")
        self.guard.commit()
        (runner,) = Store(self.connect).delegations()["runners"]
        self.assertTrue(runner["should_report"])
        self.assertAlmostEqual((runner["now"] - runner["seen_at"]).total_seconds(), 1200, delta=60)
        _, (same,) = Store(self.connect).delegated_work(hours=agent_work.HOURS)
        self.assertEqual(same["seen_at"], runner["seen_at"])
        from core.mc_delegation_dispatcher.store import DispatcherStore
        (third,) = DispatcherStore(self.connect, principal="robert", environment="dev").runner_contacts()
        self.assertEqual(third["seen_at"], runner["seen_at"])

    def test_more_jobs_than_are_read_are_still_counted(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_delegations, guild.mc_delegation_runners")
            for n in range(75):
                self.add(cur, f"job-{n}", "completed", 1)
        self.guard.commit()
        rows, runners = Store(self.connect).delegated_work(hours=agent_work.HOURS)
        self.assertEqual((len(rows), rows[0]["total"]), (60, 75))
        work = agent_work.from_rows(rows, runners, time.time())
        self.assertEqual(len(work["jobs"]) + work["more"], 75)

    def test_the_rows_both_partners_answer_from(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_delegations, guild.mc_delegation_runners")
            self.add(cur, "job-live", "running", 5, lease=60)
            self.add(cur, "job-lost", "running", 6, lease=-60)
            self.add(cur, "job-done", "completed", 1, detail='{"code": "ok", "pr_url": "https://github.com/a/b/pull/7"}')
            self.add(cur, "job-old", "completed", 90)
            cur.execute("""INSERT INTO guild.mc_delegation_runners (runner_id, state, capabilities, seen_at)
                VALUES ('mac-1', 'idle', '{"cost_enforced_actors": ["codex"]}', now()), ('odd', 'idle', '{}', now()),
                       ('v2', 'online', '["scope:build", "actor:fakework"]', now())""")
            cur.executemany("""INSERT INTO guild.mc_delegation_runners (runner_id, state, capabilities, seen_at)
                VALUES (%s, 'serving', '[]', now())""", [(f"authority/{n}",) for n in range(6)])
        self.guard.commit()
        rows, runners = Store(self.connect).delegated_work(hours=agent_work.HOURS)
        self.assertEqual([r["job_id"] for r in rows], ["job-live", "job-lost", "job-done"])
        work = agent_work.from_rows(rows, runners, time.time())
        self.assertEqual([j["state"] for j in work["jobs"]], ["running", "lapsed", "completed"])
        text = agent_work.block(work)
        self.assertIn("pull request https://github.com/a/b/pull/7", text)
        self.assertIn("Runner mac-1 (does the jobs of Codex): working on a job now.", text)
        self.assertIn("Runner v2 (does only simulated test steps)", text)
        self.assertEqual([r["id"] for r in work["runners"] if r["id"] not in ("mac-1", "v2")], [])
