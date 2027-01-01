"""What is owed is followed until its own proof arrives, and the status never says well without knowing (cube slices 2b
and 5). The second class needs a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core import agent_requests as ar  # noqa: E402
from core.cube import obligations, passes, status  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
TABLES = ("obligations, guild.verifier_runs, guild.status_passes, guild.occurrences, guild.occurrence_handed, "
          "guild.occurrence_sources, guild.supervision_decisions")


def ago(minutes):
    return NOW - timedelta(minutes=minutes)


class Rules(unittest.TestCase):
    def test_well_only_when_everything_is_known_to_pass(self):
        yes, no, unknown = {"ok": True, "why": ""}, {"ok": False, "why": "broken"}, {"ok": None, "why": "not read"}
        for inputs, well in (({"a": yes, "b": yes}, True), ({"a": yes, "b": unknown}, None), ({"a": unknown, "b": no}, False),
                             ({"a": yes, "b": no}, False), ({}, None)):
            self.assertIs(status.judge(inputs)[0], well, inputs)
        self.assertEqual(status.judge({"a": unknown, "b": no})[1], ["b: broken", "a: not read"])

    def test_cannot_say_is_never_worded_as_well(self):
        text = status.words({"well": None, "as_of": "2026-12-30T21:00:00+00:00", "reasons": ["backup: none"]})
        self.assertTrue(text.startswith("CANNOT SAY"))

    def test_a_review_time_is_understood_or_refused_never_guessed(self):
        base = datetime(2026, 12, 30, 21, 0, tzinfo=timezone.utc).timestamp()
        for text, kept in (("+4h", "20261231T010000Z"), ("+2d", "20270101T210000Z"), ("2026-12-31T12:00-06:00", "20261231T180000Z"),
                           ("20261231T180000Z", "20261231T180000Z"), ("2026-12-31T12:00", None), ("tomorrow", None),
                           ("20269999T999999Z", None), ("+0h", None)):
            self.assertEqual(ar.review_time(text, base), kept, text)

    def test_nothing_starts_unless_switched_on(self):
        self.assertIsNone(passes.start({}))
        self.assertIsNone(passes.start({"MINIMOI_CUBE_STATUS": "1"}))


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Followed(PostgresFixture, unittest.TestCase):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/occurrences/sql/001_occurrences.sql",
                  "core/occurrences/sql/002_callers.sql", "core/occurrences/sql/003_producers.sql",
                  "core/occurrences/sql/004_obligations_and_status.sql", "core/occurrences/sql/004_obligations_and_status.sql",
                  "core/occurrences/sql/008_exchange_request.sql", "core/occurrences/sql/008_exchange_request.sql")

    def setUp(self):
        self.sql(f"TRUNCATE guild.{TABLES} RESTART IDENTITY CASCADE")
        self.record = Occurrences(self.connect)
        # The approval systems' own tables are another class's to make and fill in this database. Here they are missing.
        missing = mock.patch.object(status, "EFFECTS", tuple((name, "guild.not_made_here", query) for name, _, query in status.EFFECTS))
        missing.start()
        self.addCleanup(missing.stop)

    def sql(self, text, *args):
        with self.guard.cursor() as cur:
            cur.execute(text, args or None)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def put(self, request, entry, author, minutes_ago, to="", **links):
        at = ago(minutes_ago)
        return self.record.ingest("exchange", f"{request}:{entry}{minutes_ago}", "", "message", author=author, recipient=to,
                                  happened_at=at, body=f"{entry} words", relations={"request": request, "entry": entry, **links})["no"]

    def ask(self, request, minutes_ago=60, due=None):
        links = {} if due is None else {"review_by": ago(due).strftime("%Y%m%dT%H%M%SZ")}
        return self.put(request, "ask", "claude-code", minutes_ago, to="codex", **links)

    def pass_(self, **kw):
        return passes.once(self.record, every_s=0, **kw)

    def owed(self):
        return dict(self.sql("SELECT ask_id, state FROM guild.obligations"))

    def test_only_its_own_result_from_who_owes_it_closes_an_ask(self):
        for r in ("r-1", "r-2", "r-3", "r-4", "r-5", "r-6"):
            self.ask(r, due=-60)
        self.put("r-1", "receipt", "codex", 50)                      # a pickup
        self.put("r-2", "result", "grok", 50)                        # someone else's result
        self.put("r-3", "result", "codex", 90)                       # before it was asked
        proof = self.put("r-4", "result", "codex", 50)
        self.put("r-5", "cancel", "claude-code", 50)
        self.put("r-6", "cancel", "mc", 50)
        self.pass_()
        self.assertEqual(self.owed(), {"r-1": "open", "r-2": "open", "r-3": "open", "r-4": "met", "r-5": "withdrawn",
                                       "r-6": "closed_without_result"})
        self.assertEqual(self.sql("SELECT closing_ref, closed_by, accepted_at FROM guild.obligations WHERE ask_id = 'r-4'"),
                         [(proof, "codex", None)])

    def test_overdue_is_found_is_not_well_and_a_late_result_closes_it(self):
        ref = self.ask("r-1", due=10)
        got = self.pass_()
        self.assertEqual([(f["kind"], f["ref"], f["owed_by"]) for f in got["verifier"]["findings"]], [("overdue", f"o-{ref}", "codex")])
        self.assertIs(got["status"]["well"], False)
        self.assertIn("1 asks are past their review time", got["status"]["reasons"][0])
        self.put("r-1", "result", "codex", 1)
        self.assertTrue(self.pass_()["verifier"]["clean"])
        self.assertEqual(self.owed(), {"r-1": "met"})

    def reports(self, request, author, minutes_ago, words):
        return self.record.ingest("exchange", f"{request}:{author}{minutes_ago}", "", "message", author=author, recipient="", happened_at=ago(minutes_ago),
                                  body=words, relations={"request": request, "entry": "progress"})["no"]

    def terms(self, request):
        return self.sql("SELECT accepted_by, accepted_ref, review_at, state FROM guild.obligations WHERE ask_id = %s", request)[0]

    def test_only_the_party_that_owes_it_accepts_and_only_in_the_fixed_words(self):
        late = ago(5).strftime("%Y%m%dT%H%M%SZ")
        for r in ("r-1", "r-2", "r-3", "r-4", "r-5"):
            self.ask(r)
        first = self.reports("r-1", "codex", 50, f"Accepted this request; result by {late}.\nI start now.")
        self.reports("r-1", "codex", 40, "Accepted this request; result by 20990101T000000Z.")          # the first promise stands
        self.reports("r-2", "grok", 50, "Accepted this request.")                                          # not the one who owes it
        self.reports("r-3", "codex", 50, "Accepted this request, I think. Accepted this request.")        # only talk
        bad = self.reports("r-4", "codex", 50, "Accepted this request; result by 20260231T250000Z.")     # no such day: accepted, no date
        both = self.reports("r-5", "codex", 50, "Accepted this request.")
        self.put("r-5", "result", "codex", 45)
        got = self.pass_()["verifier"]
        self.assertEqual((got["accepted"], got["clean"]), (3, False))
        self.assertEqual(self.terms("r-1")[:2] + self.terms("r-1")[3:], ("codex", first, "overdue"))
        self.assertEqual(self.terms("r-2"), (None, None, None, "open"))
        self.assertEqual(self.terms("r-3"), (None, None, None, "open"))
        self.assertEqual(self.terms("r-4"), ("codex", bad, None, "open"))
        self.assertEqual(self.terms("r-5"), ("codex", both, None, "met"))
        self.assertEqual(self.pass_()["verifier"]["accepted"], 0)

    def test_an_acceptance_does_not_move_the_time_the_ask_set(self):
        self.ask("r-1", due=10)
        self.reports("r-1", "codex", 50, "Accepted this request; result by 20990101T000000Z.")
        self.assertFalse(self.pass_()["verifier"]["clean"])
        self.assertEqual(self.terms("r-1")[3], "overdue")

    def test_an_ask_without_a_review_time_is_listed_and_is_not_missed_work(self):
        self.ask("r-1")
        got = self.pass_()["verifier"]
        self.assertEqual(([f["kind"] for f in got["findings"]], got["clean"]), (["missing_terms"], True))
        self.assertEqual((self.pass_()["verifier"]["new"], len(self.owed())), (0, 1))

    def test_closing_what_arrived_does_not_read_the_whole_record_for_each_ask(self):
        """Staging, 31 Dec: 328 open asks in 7,600 rows took 11 seconds, over the record's limit, and closed nothing."""
        self.sql("""INSERT INTO guild.occurrences (source, source_id, revision, sort, author, recipient, happened_at, body, relations)
            SELECT 'exchange', 'v-' || r || ':' || e, '', 'message', CASE e WHEN 'ask' THEN 'claude-code' ELSE 'codex' END,
                   CASE e WHEN 'ask' THEN 'codex' ELSE '' END, now() - make_interval(mins => CASE e WHEN 'ask' THEN 60 ELSE 30 END),
                   'words', jsonb_build_object('request', 'v-' || r, 'entry', e)
            FROM generate_series(1, 1500) r, unnest(ARRAY['ask', 'progress', 'result']) e""")
        with self.guard.cursor() as cur:
            cur.execute(obligations.INTAKE)
            cur.execute("EXPLAIN " + obligations.SETTLE)
            self.assertIn("occurrences_exchange_request", "\n".join(r[0] for r in cur.fetchall()))
        self.guard.rollback()
        got = self.pass_()["verifier"]
        self.assertEqual((got["new"], got["closed"], got["clean"]), (1500, 1500, True))

    def healthy(self):
        for source in ("producer:release", "producer:job", "producer:backup", "producer:guard"):
            self.record.heard(source)
        self.record.ingest("backup", "dev:backup-s3", "a", "backup result", happened_at=ago(60), baseline=True)

    def test_what_is_not_known_keeps_it_from_saying_well(self):
        self.healthy()
        doc = self.pass_()["status"]
        inputs = {k: v["ok"] for k, v in doc["inputs"].items()}
        self.assertEqual(inputs, {"verifier": True, "sources": True, "backup": True, "effects": None, "owner_route": None})
        self.assertIsNone(doc["well"])
        for name in ("partner actions", "delegated jobs", "supervision decisions"):         # their tables are missing here
            self.assertIn(name, doc["inputs"]["effects"]["not_read"])

    def test_a_silent_producer_and_an_old_backup_cannot_say_and_a_failing_backup_is_not_well(self):
        self.healthy()
        self.sql("UPDATE guild.occurrence_sources SET heard_at = now() - interval '1 hour' WHERE source = 'producer:job'")
        self.sql("UPDATE guild.occurrences SET happened_at = now() - interval '3 days' WHERE source = 'backup'")
        inputs = self.pass_()["status"]["inputs"]
        self.assertEqual((inputs["sources"]["ok"], inputs["backup"]["ok"]), (None, None))
        self.assertIn("producer:job", inputs["sources"]["why"])
        self.record.ingest("job", "dev:backup-s3", "x", "job health", happened_at=NOW, relations={"needs_action": True})
        self.record.ingest("job", "prod:backup-s3", "x", "job health", happened_at=NOW, relations={"needs_action": True})
        self.assertIs(self.pass_()["status"]["well"], False)
        self.assertIs(self.pass_(where="other")["status"]["inputs"]["backup"]["ok"], None)

    def test_an_action_with_no_confirmed_result_is_not_well(self):
        self.healthy()
        self.record.ingest("guard", "w-1:3", "held", "guard result", relations={"state": "held"})
        effects = self.pass_()["status"]["inputs"]["effects"]
        self.assertIs(effects["ok"], False)
        self.assertEqual(effects["why"], f"no confirmed result: work threads (since {effects['since']['work threads'][:10]})")
        self.record.ingest("guard", "w-1:3", "done", "guard result", relations={"state": "done"})
        self.assertIsNone(self.pass_()["status"]["inputs"]["effects"]["ok"])

    def test_one_input_that_breaks_is_said_and_stops_no_other(self):
        self.healthy()
        self.sql("ALTER TABLE guild.expected_sources RENAME TO expected_gone")
        try:
            doc = self.pass_()["status"]
        finally:
            self.sql("ALTER TABLE guild.expected_gone RENAME TO expected_sources")
        self.assertIn("could not be read", doc["inputs"]["sources"]["why"])
        self.assertTrue(doc["inputs"]["backup"]["ok"])

    def test_two_processes_make_one_pass(self):
        self.assertIsNotNone(passes.once(self.record))
        self.assertIsNone(passes.once(self.record))
        self.assertEqual(self.sql("SELECT count(*) FROM guild.status_passes"), [(1,)])


if __name__ == "__main__":
    unittest.main()
