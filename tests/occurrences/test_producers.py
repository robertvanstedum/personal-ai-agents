"""Releases, jobs, backups and guarded effects join the record from the server (cube slice 2). Needs a disposable
PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest

from psycopg2.extras import RealDictCursor

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.occurrences import producers, reading, told  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso(minutes_ago=0):
    return (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Threads:
    """The two reads of the work-thread client the guard's producer uses."""

    def __init__(self, state="running"):
        self.state = state

    def works(self, actor, limit):
        return [{"work": "w-1", "ref": "T-1"}]

    def effects(self, work, actor):
        return [{"no": 3, "kind": "merge", "target": "o/r#7@" + "a" * 40 + ">next", "state": self.state,
                 "proposed_by": "codex"}]


class Off(unittest.TestCase):
    def test_nothing_starts_unless_switched_on(self):
        for env in ({}, {"MINIMOI_OCCURRENCES": "1"}, {"MINIMOI_CUBE_PRODUCERS": "1"}):
            self.assertIsNone(producers.start(env))


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Brought(PostgresFixture, unittest.TestCase):
    migrations = ("core/occurrences/sql/001_occurrences.sql", "core/occurrences/sql/002_callers.sql",
                  "core/occurrences/sql/003_producers.sql", "core/occurrences/sql/003_producers.sql")

    def setUp(self):
        self.sql("TRUNCATE guild.occurrences, guild.occurrence_handed, guild.occurrence_sources, guild.intake_held "
                 "RESTART IDENTITY CASCADE")
        self.record = Occurrences(self.connect)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def sql(self, text):
        with self.guard.cursor() as cur:
            cur.execute(text)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def words(self, source):
        return [r[0] for r in self.sql(f"SELECT body FROM guild.occurrences WHERE source = '{source}' ORDER BY no")]

    def deploy(self, status, tag="abc1234"):
        (self.dir / "status.json").write_text(json.dumps({
            "environment": "dev", "observed_at": iso(1), "status": status, "requested_tag": tag, "selected": ["portal"],
            "manifest": {"subject": "A clearer Curator"}}))
        return producers.release(self.record, self.dir)

    def watchdog(self, code, minutes_ago=0, backup_at=None):
        item = {"id": "nightly", "name": "Nightly job", "code": code, "light": "red" if code == "failed" else "green"}
        copy = {"id": "backup-s3", "name": "Backup to S3", "code": "ok", "light": "green", "evidence_at": backup_at or iso(60),
                "last_success_at": backup_at or iso(60)}
        (self.dir / "health-prod.json").write_text(json.dumps({
            "schema_version": 1, "host": "prod", "checked_at": iso(minutes_ago), "items": [item, copy]}))

    def test_a_release_is_recorded_once_and_only_when_finished(self):
        self.assertEqual(self.deploy("deployment_in_progress"), 0)
        self.assertEqual((self.deploy("selected_images_observed"), self.deploy("selected_images_observed")), (1, 0))
        self.assertEqual(self.deploy("selected_image_check_failed", "def5678"), 1)
        good, bad = self.words("release")
        self.assertIn("Release abc1234 on dev: the selected containers are running it.", good)
        self.assertIn("A clearer Curator", good)
        self.assertIn("THE CHECK FAILED", bad)

    def test_staging_has_a_delivery_record_in_its_place(self):
        def promote(minutes_ago, **changed):
            row = {"name": "minimoi-portal", "promoted": True}
            (self.dir / "staging-delivery.json").write_text(json.dumps({
                "format": "minimoi.staging-delivery/1", "recorded_at": iso(minutes_ago), "status": "deployed", "release": "p2-cube",
                "commit": "a" * 40, "branches": ["claude/x"], "by": "claude-code", "confirmed": True,
                "containers": [row, {"name": "minimoi-german"}], **changed}))
            return producers.release(self.record, self.dir)
        self.assertEqual((promote(9), promote(9), promote(5, status="rolled_back", confirmed=False)), (1, 0, 1))
        there, back = self.words("release")
        self.assertIn("Release p2-cube on staging: deployed by claude-code, confirmed by the running images. Containers: minimoi-portal.", there)
        self.assertIn("ROLLED BACK by claude-code, NOT CONFIRMED", back)
        with self.assertRaises(ValueError):
            promote(1, format="something else")
        self.assertEqual(self.deploy("selected_images_observed"), 1)          # where a deploy leaves its own file, that one counts

    def test_a_job_is_news_when_it_breaks_and_when_it_returns(self):
        for code, ago, added in (("ok", 50, 0), ("failed", 40, 1), ("failed", 30, 0), ("ok", 20, 1), ("ok", 10, 0)):
            self.watchdog(code, ago)
            self.assertEqual(producers.job(self.record, self.dir), added, (code, ago))
        broke, back = self.words("job")
        self.assertIn("needs action: last run failed", broke)
        self.assertIn("no longer needing action", back)

    def test_a_backup_is_kept_and_never_news(self):
        self.watchdog("ok")
        self.assertEqual((producers.backup(self.record, self.dir), producers.backup(self.record, self.dir)), (1, 0))
        self.watchdog("ok", backup_at=iso(5))
        self.assertEqual(producers.backup(self.record, self.dir), 1)
        self.assertEqual(self.record.waiting("mc")["total"], 0)

    def test_a_backup_counts_when_it_has_ended_well_and_not_before(self):
        """The watchdog's own report of a job, from its first minute to its end (core/jobs/health.py)."""
        from core.jobs import health
        def report(state, finished, success):
            doc = {"state": state, "started_at": iso(30), "finished_at": finished, "last_success_at": success}
            code = "failed" if state == "failed" else "ok"
            (self.dir / "health-prod.json").write_text(json.dumps({"schema_version": 1, "host": "prod", "checked_at": iso(), "items": [
                {"id": "backup-s3", "name": "Backup", "code": code, "light": "green", "evidence_at": health.evidence_at(code, doc),
                 "last_success_at": success}]}))
            return producers.backup(self.record, self.dir)
        self.assertEqual(report("running", None, None), 0)                      # the very first one, still running
        self.assertEqual(report("ok", iso(1500), iso(1500)), 1)
        self.assertEqual(report("running", None, iso(1500)), 0)
        self.assertEqual(report("failed", iso(5), iso(1500)), 0)
        self.assertEqual(report("ok", iso(2), iso(2)), 1)
        self.assertEqual(len(self.words("backup")), 2)

    def test_an_old_watchdog_report_is_brought_in_and_is_not_heard_from(self):
        """31 December 2026: the report stood still for 26 hours, and every look at it counted as news from the watchdog."""
        def look(host):
            return producers.look(self.record, {"backup": producers.timely(producers.backup, host, self.dir)})["backup"]
        self.watchdog("ok", minutes_ago=60 * 5)
        self.assertIsNone(look("prod"))
        self.assertEqual(len(self.words("backup")), 1)
        self.assertNotIn("producer:backup", self.record.sources())
        self.watchdog("ok", minutes_ago=-60 * 24)            # a clock a day ahead (Codex, 1 January 2027)
        self.assertIsNone(look("prod"))
        self.assertNotIn("producer:backup", self.record.sources())
        self.watchdog("ok", minutes_ago=50)
        self.assertIsNone(look("dev"))                       # another host's fresh report says nothing of this one
        self.assertEqual(look("prod"), 0)
        self.assertIn("producer:backup", self.record.sources())

    def test_productions_own_backup_counts_by_the_name_its_watchdog_signs_with(self):
        """The status asked for ``prod`` and production's watchdog signs ``ec2``: it would never have seen a backup there."""
        from core import cube
        from core.cube import status
        script = (ROOT / "scripts/jobs/host_watchdog.sh").read_text()
        jobs = json.loads((ROOT / "config/scheduled_jobs.json").read_text())["jobs"]
        for role, word in (("production", "production"), ("standby", "staging")):
            here = cube.host({"MINIMOI_ROLE": role})
            self.assertEqual(cube.PLACES[here], word)
            self.assertIn(f"  {here}) tools=", script)
            self.assertTrue([j for j in jobs if j["host"] == here and "backup" in j["id"]])
            (self.dir / f"health-{here}.json").write_text(json.dumps({"schema_version": 1, "host": here, "checked_at": iso(5), "items": [
                {"id": "backup-s3", "name": "Backup", "code": "ok", "light": "green", "evidence_at": iso(60),
                 "last_success_at": iso(60)}]}))
            producers.look(self.record, {"backup": producers.timely(producers.backup, here, self.dir)})
            with self.guard.cursor(cursor_factory=RealDictCursor) as cur:
                self.assertTrue(status._backup(cur, datetime.now(timezone.utc), here)["ok"], here)
            self.guard.commit()

    def test_a_guarded_effect_joins_when_it_settles_and_an_unknown_result_is_said(self):
        threads = Threads()

        def look():
            return producers.look(self.record, {"guard": lambda r: producers.guard(r, threads, "owner")})["guard"]
        self.assertEqual(look(), 0)
        threads.state = "held"
        self.assertEqual((look(), look()), (1, 0))
        threads.state = "done"
        self.assertEqual(look(), 1)
        held, done = self.words("guard")
        self.assertIn("NO CONFIRMED RESULT", held)
        self.assertIn("was carried out", done)
        self.assertEqual(self.record.waiting("cos")["total"], 2)

    def test_what_had_settled_before_the_first_look_is_not_news(self):
        self.assertEqual(producers.guard(self.record, Threads("done"), "owner"), 1)
        self.assertEqual(self.record.waiting("mc")["total"], 0)

    def test_one_that_cannot_be_read_stops_no_other_and_is_not_heard_from(self):
        self.watchdog("failed")                               # no release file here
        todo = {"release": lambda r: producers.release(r, self.dir), "job": lambda r: producers.job(r, self.dir)}
        self.assertEqual(producers.look(self.record, todo), {"release": None, "job": 1})
        self.assertEqual(set(self.record.sources()), {"producer:job"})
        (self.dir / "health-prod.json").unlink()
        self.assertEqual(producers.look(self.record, todo), {"release": None, "job": None})

    def test_the_same_item_with_other_words_is_held_and_the_first_stays(self):
        got = [self.record.ingest("session-note", "s-1", "", "note", author="codex", body=w) for w in ("One.", "One.", "Two.")]
        self.assertEqual([r["state"] for r in got], ["recorded", "same", "held"])
        self.assertEqual(len({r["no"] for r in got}), 1)
        self.assertEqual(self.words("session-note"), ["One."])
        self.assertEqual(self.sql("SELECT differs FROM guild.intake_held"), [(["body_sha256"],)])

    def test_the_same_words_from_another_author_or_for_other_readers_are_held_too(self):
        """Codex's contract review, point 1: equal words are not an equal item, and a replay never widens who may read it."""
        base = {"author": "codex", "body": "One.", "readers": ("mc",), "relations": {"thread": "T-1"}}
        put = lambda **more: self.record.ingest("session-note", "s-2", "", "note", **{**base, **more})  # noqa: E731
        self.assertEqual([put()["state"], put()["state"]], ["recorded", "same"])
        for more in ({"author": "grok"}, {"readers": ("mc", "cos")}, {"recipient": "cos"}, {"relations": {"thread": "T-2"}}):
            self.assertEqual(put(**more)["state"], "held", more)
        self.assertEqual({d for (ds,) in self.sql("SELECT differs FROM guild.intake_held") for d in ds},
                         {"author", "readers", "recipient", "relations"})
        self.assertEqual(self.sql("SELECT author, readers FROM guild.occurrences"), [("codex", ["mc"])])
        self.assertIsNone(self.record.one("cos", 1))

    def test_a_partner_is_handed_it_as_the_platforms_record_and_can_open_it(self):
        self.deploy("selected_images_observed")
        text, shown = told.compose("mc", self.record.waiting("mc"), {}, NOW)
        self.assertIn(f"release, recorded by the platform (o-{shown[0]})", text)
        lines, _ = reading.one(self.record, "mc", shown[0])
        self.assertIn("Commit: A clearer Curator", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
