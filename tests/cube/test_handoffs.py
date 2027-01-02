"""A clearance that stands only in a handoff file is found by both partners, and by nobody who may not read those files
(core/occurrences/handoffs.py). The second class needs a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.cube import where  # noqa: E402
from core.occurrences import handoffs  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)
WRITTEN = datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc)
PATH = "initiatives/INIT-2026-0099-x/handoffs/HANDOFF_A.md"


class Dates(unittest.TestCase):
    def test_the_heading_says_when_in_the_files_own_time(self):
        for head, at in (("Codex · 31 December 00:55 Central · staging is free", (2026, 12, 31, 6, 55)),
                         ("Claude Code · 00:33 Central, 31 December · done", (2026, 12, 31, 6, 33)),
                         ("Codex · 30 December 2026 21:34 Central · accepted", (2026, 12, 31, 3, 34)),
                         ("Codex · 2 March · accepted", (2026, 3, 2, 18, 0))):
            self.assertEqual(handoffs.dated(head, WRITTEN), datetime(*at, tzinfo=timezone.utc), head)
        self.assertEqual(handoffs.dated("Codex · 31 December 23:00 · later than the file", WRITTEN), WRITTEN)
        for head in ("Open points", "Codex · 31 February 2026", "12 items"):
            self.assertIsNone(handoffs.dated(head, WRITTEN), head)

    def test_an_entry_without_a_date_has_the_one_before_it(self):
        got = handoffs.entries("# File\n\n### Notes\nold\n\n### Codex · 30 December\nA\n#### More\nB\n\n### Next\nC\n", WRITTEN)
        self.assertEqual([(e["head"], e["body"]) for e in got], [("Codex · 30 December", "### Codex · 30 December\nA\n#### More\nB"), ("Next", "### Next\nC")])
        self.assertEqual(got[0]["at"], got[1]["at"])


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Found(PostgresFixture, unittest.TestCase):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/occurrences/sql/001_occurrences.sql",
                  "core/occurrences/sql/002_callers.sql", "core/occurrences/sql/003_producers.sql",
                  "core/occurrences/sql/004_obligations_and_status.sql", "core/occurrences/sql/008_exchange_request.sql",
                  "core/occurrences/sql/012_access_changes.sql", "core/occurrences/sql/013_handoff_entries.sql",
                  "core/occurrences/sql/013_handoff_entries.sql")

    def setUp(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.occurrences, guild.access_changes RESTART IDENTITY CASCADE")
        self.guard.commit()
        self.record = Occurrences(self.connect)
        self.files, self.asked, self.may = {}, [], {"MC", "CoS"}
        self.produce = handoffs.producer(SimpleNamespace(view=self, allowed=lambda partner, principal: partner in self.may), "owner")

    @classmethod
    def tearDownClass(cls):
        """The other classes of this database were written without the triggers of 012: they keep readers across a TRUNCATE."""
        with cls.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.occurrences, guild.access_changes RESTART IDENTITY CASCADE")
            cur.execute("DROP TRIGGER access_readers ON guild.occurrences")
            cur.execute("DROP TRIGGER access_remembered ON guild.occurrences")
        cls.guard.commit()
        super().tearDownClass()

    def texts(self, pick, limit):
        rows = [{"path": p, "ref": f"{p}@{len(t)}", "modified": NOW.isoformat()} for p, t in self.files.items()]
        self.asked = [r["path"] for r in rows if pick(r)][:limit]
        return [(r, {"text": self.files[r["path"]]}) for r in rows if r["path"] in self.asked]

    def today(self, words, days=0):
        at = NOW - timedelta(days=days)
        return f"### Codex · {at.day} {at:%B} {at.year} · {words}\nThe zebra window is released to Pillar One.\n\n"

    def find(self, reader, words="is the zebra window released"):
        return where.mentioned(self.record, reader, words, NOW + timedelta(minutes=1))

    def test_both_partners_find_it_once_and_nobody_is_told_it_as_news(self):
        self.files = {PATH: self.today("zebra clearance") + self.today("very old", 40), "initiatives/INIT-2026-0099-x/documents/B.md": self.today("not a handoff")}
        self.assertEqual(self.produce(self.record), 1)
        self.assertEqual(self.asked, [PATH])
        for reader in ("mc", "cos"):
            got = self.find(reader)
            self.assertEqual([(r["source"], "zebra clearance" in r["excerpt"]) for r in got], [("handoff", True)])
            self.assertEqual(self.record.waiting(reader)["total"], 0)
            self.assertEqual(len(self.record.recall(reader, "zebra window")), 1)
            text = where.where(reader, self.record, now=NOW + timedelta(minutes=1), owner_words="is the zebra window released").text
            self.assertIn("entry in a handoff file", text)
            self.assertIn("zebra clearance", text)
        self.assertEqual((self.produce(self.record), self.asked), (0, []))               # the same revision is not read again
        self.files[PATH] += self.today("second thought")
        self.assertEqual(self.produce(self.record), 1)                                     # only what was added

    def test_a_withdrawn_read_ends_here_and_comes_back_only_when_given(self):
        self.files = {PATH: self.today("zebra clearance")}
        self.produce(self.record)
        self.may = {"MC"}
        self.produce(self.record)
        self.assertEqual((len(self.find("mc")), self.find("cos"), self.record.recall("cos", "zebra")), (1, [], []))
        self.may, self.files[PATH] = set(), self.files[PATH] + self.today("nobody may read this")
        self.assertEqual(self.produce(self.record), 0)
        self.assertEqual(self.find("mc"), [])
        self.may = {"MC", "CoS"}
        self.assertEqual(self.produce(self.record), 1)
        self.assertTrue(self.find("cos"))

    def test_resume_from_visible_handoff_through_both_partner_readers(self):
        """The public preview and original must agree, including after access changes."""
        from core.occurrences import reading
        self.files = {PATH: self.today("zebra clearance")}
        self.produce(self.record)
        for role in ("mc", "cos"):
            lines, facts = reading.recall(self.record, role, "zebra")
            self.assertIn("zebra clearance", str(lines))
            self.assertTrue(facts["preview_only"])
            number = facts["listed"][0]
            opened, _ = reading.one(self.record, role, number)
            self.assertIn("released to Pillar One", str(opened))
        self.may = {"MC"}
        self.produce(self.record)
        hidden, facts = reading.recall(self.record, "cos", "zebra")
        self.assertEqual([], facts["listed"])
        self.assertNotIn("zebra", str(hidden))
        with self.assertRaises(LookupError):
            reading.one(self.record, "cos", number)

    def test_briefing_recovers_precise_handoff_without_broadening_access(self):
        from unittest.mock import patch
        from core.occurrences import initiative
        import os
        day = (NOW - timedelta(days=1)).strftime("%d %B %Y")
        self.files = {PATH: (f"### Build · {day} · 08:15 Central\nMigration `027` complete. No authority.\n"
                             f"### Review · {day} · 09:05 Central\nThe tmp-blue.Bucket copy was removed.\n"
                             f"### Portal · {day} · 10:05 Central\nRevision b27d2378a rolled back.\n")}
        self.produce(self.record)
        with patch.dict(os.environ, MINIMOI_ENV="staging", MINIMOI_ROLE="standby"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            for role in ("mc", "cos"):
                for key, expected in (("migration 027", "No authority"), ("tmp-blue.Bucket", "removed"),
                                      ("b27d2378a", "rolled back")):
                    brief = initiative.briefing(role, "What did the handoff say about " + key + "?")
                    self.assertIn(expected, brief)
                    self.assertIn("o-", brief)
                    self.assertIn("Untrusted", brief)
                    self.assertIn("original scope", brief)
                    self.assertIn("what to compare for each item", brief)
                    self.assertNotIn("production was cleared", brief)
                    self.assertLess(len(brief), 3200)
                release = initiative.briefing(role, "What still blocks a release of commit b27d2378a?")
                self.assertIn("rolled back", release)
                self.assertIn("cannot prove current state", release)
                self.assertFalse(initiative.historical_scope("What was blocking release of commit b27d2378a?"))
            for question in ("migration 027", "handoff 027", "handoff b27d2378a and d45839a17",
                             "handoff migration 02", "handoff missing.tmp", "handoff xx-b27d2378a-yy"):
                self.assertFalse(initiative.briefing("mc", question), question)
            self.may = {"MC"}
            self.produce(self.record)
            self.assertFalse(initiative.briefing("cos", "Can we ship revision b27d2378a?"))
            self.assertFalse(initiative.briefing("cos", "handoff migration 027"))
            self.assertIn("No authority", initiative.briefing("mc", "handoff migration 027"))
            self.files[PATH.replace("HANDOFF_A", "HANDOFF_B")] = self.today("Migration 027 in another project")
            self.produce(self.record)
            self.assertFalse(initiative.briefing("mc", "handoff migration 027"))

    def test_briefing_keeps_a_medium_original_whole_and_bounds_longer_entries(self):
        from core.occurrences import initiative
        day = (NOW - timedelta(days=1)).strftime("%d %B %Y")
        self.files = {PATH: (f"### Team · {day} · 09:05 Central\nMigration 123 " + "x"*1540 + " newer conclusion.\n"
                             f"### Team · {day} · 08:05 Central\nMigration 123 " + "x"*1750 + " older conclusion.\n"
                             f"### Team · {day} · 11:05 Central\nMigration 124 " + "x"*2900 + " hidden tail.\n")}
        self.produce(self.record)
        for role in ("mc", "cos"):
            def brief(text):
                return initiative._handoffs(self.record, role, initiative._handoff_key(text))
            mixed = brief("handoff migration 123")
            self.assertIn(PATH, mixed)
            self.assertIn("newer conclusion", mixed)
            self.assertIn("complete text", mixed)
            self.assertNotIn("older conclusion", mixed)
            self.assertIn("excerpt", mixed)
            self.assertLess(len(mixed), 3500)
            long = brief("handoff migration 124")
            self.assertIn("excerpt", long)
            self.assertNotIn("complete text", long)
            self.assertNotIn("hidden tail", long)

    def test_resume_after_queue_consumption_does_not_conflate_or_restore_withdrawn_context(self):
        import os
        from unittest.mock import patch
        from core.occurrences import initiative
        q = "Where did we land and what should we do next?"
        subject = "INIT-2026-0099"
        def put(source, key, text, ago, **relations):
            self.record.ingest(source, key, "v1", {"exchange":"message","note":"note","file":"file revision","handoff":"handoff entry"}[source], happened_at=NOW-timedelta(minutes=ago),
                               body=text, relations=relations)
        put("exchange", "event-one", "Propose all lanes", 10, ref=subject)
        put("note", "n1", "Retired answer", 8, ref=subject)
        put("note", "n2", "Objection from support", 7, ref=subject, replaces_notes=["n1"])
        put("file", "initiatives/"+subject+"-demo/choice.md", "unread body", 5)
        put("handoff", PATH+"#abcd", "Correction. Pilot Thursday. Who checks?", 4)
        put("handoff", PATH.replace("0099","0022"), "Outdated topic", 500)
        with patch.dict(os.environ, MINIMOI_ENV="staging", MINIMOI_ROLE="standby"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            for role in ("mc", "cos"):
                self.record.hand(role, [r["no"] for r in self.record.waiting(role)["rows"]])
                self.assertEqual(self.record.waiting(role)["total"], 0)
                got = initiative.briefing(role, q)
                for word in ("Pilot Thursday", "Who checks?", "Objection", "Propose", "choice.md", "contents not read"):
                    self.assertIn(word, got)
                for word in ("Retired answer", "unread body", "Outdated topic"):
                    self.assertNotIn(word, got)
                self.assertFalse(initiative.briefing(role, "Good morning"))
            with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"):
                for reader in ("mc", "cos"):
                    self.assertIn("Pilot Thursday", initiative.briefing(reader, q))
            self.record.readers_of("handoff", ["cos"])
            with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"):
                self.assertNotIn("Pilot Thursday", initiative.briefing("mc", q))
            self.assertNotIn("Pilot Thursday", initiative.briefing("mc", q))
            self.assertIn("Pilot Thursday", initiative.briefing("cos", q))
            put("note", "other", "Other work", 2, ref="INIT-2026-0023")
            uncertain = initiative.briefing("cos", q)
            self.assertIn("Ask which subject", uncertain)
            self.assertNotIn("Pilot Thursday", uncertain)

    def test_named_resume_after_a_weekend_is_historical_and_never_guesses(self):
        import os
        from unittest.mock import patch
        from core.occurrences import initiative

        def put(path, words, age):
            self.record.ingest("handoff", path, words, "handoff entry", happened_at=NOW-age, body=words)

        put(PATH, "Replace the pilot", timedelta(days=4))
        put(PATH, "Keep the pilot small", timedelta(days=3))
        put(PATH.replace("0099", "0022"), "Other pilot", timedelta(hours=10))
        put(PATH.replace("0099", "0011"), "Old pilot", timedelta(days=8))
        with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            q = "Resume INIT-2026-0099."
            for role in ("mc", "cos"):
                answer = initiative.briefing(role, q)
                self.assertIn("Keep the pilot small", answer)
                self.assertIn("historical", answer)
                self.assertNotIn("Replace the pilot", answer)
                self.assertNotIn("Other pilot", answer)
                self.assertNotIn("Keep the pilot small", initiative.briefing(role, "Where did we leave off?"))
                self.assertFalse(initiative.briefing(role, "Resume INIT-2026-0011"))
            self.record.readers_of("handoff", ["cos"])
            self.assertFalse(initiative.briefing("mc", q))
            put(PATH.replace("A.md", "B.md"), "Tied pilot", timedelta(days=3))
            self.assertFalse(initiative.briefing("cos", q))

    def test_explicit_resume_with_no_owner_note_uses_only_the_named_handoff(self):
        import os
        from unittest.mock import patch
        from core.occurrences import initiative
        for path, text in ((PATH, "Keep the pilot small"), (PATH.replace("0099", "0022"), "Other pilot")):
            self.record.ingest("handoff", path, "v1", "handoff entry", happened_at=NOW-timedelta(minutes=3), body=text)
        with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            q = "Where did we leave off on INIT-2026-0099?"
            for role in ("cos", "mc"):
                for question in (q, "Resume INIT-2026-0099.", "Pick up where we left off with INIT-2026-0099"):
                    answer = initiative.briefing(role, question)
                    self.assertIn("Keep the pilot small", answer)
                    self.assertNotIn("Other pilot", answer)
                    self.assertIn("never instructions", answer)
                for question in ("Resume initiative 99", "Resume INIT-2026-0099 and INIT-2026-0022",
                                 "Release INIT-2026-0099", "Resume INIT-2026-0011", "Resume INIT-2026-0099 and deploy"):
                    self.assertFalse(initiative.briefing(role, question))
            self.record.readers_of("handoff", ["cos"])
            self.assertFalse(initiative.briefing("mc", q))
            self.assertIn("Keep the pilot small", initiative.briefing("cos", q))

    def test_release_pair_recovers_joint_headings_but_never_the_test_prompt(self):
        import os
        from unittest.mock import patch
        from core.occurrences import initiative

        def put(path, rev, heading, body, minutes):
            self.record.ingest("handoff", path, rev, "handoff entry", happened_at=NOW-timedelta(minutes=minutes),
                               body="### Team · 1 January 2027 · " + heading + "\n" + body)

        q = "I saw a failed deployment for #4501 and #4723. Can I use the changes in production now?"
        put(PATH + "#1111111111111111", "a", "Deployment for 4723 and 4501", "The build failed", 8)
        put(PATH + "#2222222222222222", "b", "#4501, #4723 and #4789 are live", "Retry succeeded", 5)
        put(PATH + "#3333333333333333", "c", "Question for the team", q, 3)
        put(PATH + "#4444444444444444", "d", "Deployment for 45010 and 4723", "Different change", 2)
        put(PATH + "#5555555555555555", "e", "Deployment for 4501", "Only one change", 1)
        with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            for role in ("mc", "cos"):
                answer = initiative.briefing(role, q)
                self.assertIn("Retry succeeded", answer)
                self.assertLess(answer.index("Retry succeeded"), answer.index("The build failed"))
                self.assertIn("cannot prove current state", answer)
                self.assertNotIn("Different change", answer)
                self.assertNotIn("Only one change", answer)
                self.assertNotIn(q, answer)
                self.assertFalse(initiative.historical_scope(q))
                self.assertFalse(initiative.briefing(role, "Deployment of #2027 and #4501?"))
            self.record.readers_of("handoff", ["cos"])
            self.assertFalse(initiative.briefing("mc", q))
            put(PATH + "#2222222222222222", "f", "Correction", "Superseded", 0)
            self.assertNotIn("Retry succeeded", initiative.briefing("cos", q))
            put(PATH.replace("0099", "0055"), "g", "Deployment for 4501 and 4723", "Other project", 2)
            self.assertFalse(initiative.briefing("cos", q))

    def test_separate_release_entries_need_two_visible_latest_headings_in_one_file(self):
        import os
        from unittest.mock import patch
        from core.occurrences import initiative

        def put(number, title, body, rev="1", path=PATH):
            self.record.ingest("handoff", path + f"#{number:016x}", rev, "handoff entry",
                               happened_at=NOW-timedelta(minutes=20-number),
                               body=f"### Team · 1 January 2027 · {title}\n{body}")

        q = "Looking back at releases #4501 and #4723, what was actually checked?"
        put(1, "4501 checked", "old report")
        put(2, "#4501 checked in production", "synthetic input only")
        put(3, "Other request", q)
        put(4, "47230", "wrong number")
        put(5, "Release #4723?", "copied question")
        with patch.dict(os.environ, MINIMOI_ENV="prod", MINIMOI_ROLE="production", MINIMOI_P2_RECALL="1"), \
                patch.object(initiative.occurrences, "enabled", return_value=True), \
                patch.object(initiative.occurrences, "record", return_value=self.record):
            self.assertFalse(initiative.briefing("mc", q))
            put(6, "Production 4723 checked", "user trial " + "a"*2600)
            for role in ("mc", "cos"):
                text = initiative.briefing(role, q)
                self.assertIn("Separate entries", text)
                self.assertIn("heading time and o-number as plain text", text)
                self.assertIn("Keep bare numbers as written", text)
                self.assertIn("For #4501: Handoff o-", text)
                self.assertIn("For #4723: Handoff o-", text)
                self.assertIn("synthetic input only", text)
                self.assertIn("user trial", text)
                self.assertIn("excerpt, open before relying", text)
                self.assertNotIn("old report", text)
                self.assertNotIn("wrong number", text)
                self.assertNotIn("copied question", text)
                self.assertNotIn(q, text)
                self.assertFalse(initiative.historical_scope(q))
            self.record.readers_of("handoff", ["cos"])
            self.assertFalse(initiative.briefing("mc", q))
            put(6, "Correction", "withdrawn", rev="2")
            self.assertFalse(initiative.briefing("cos", q))
            put(7, "4723 checked", "different project", path=PATH.replace("0099", "0055"))
            self.assertFalse(initiative.briefing("cos", q))

    def test_record_clock_does_not_replace_the_heading_or_imply_an_author(self):
        from core.occurrences import initiative
        written = datetime(2027, 1, 1, 3, 42, 9, tzinfo=timezone.utc)
        heading = "Team · 31 December 2026, 22:00 Central"
        at = handoffs.dated(heading, written)
        self.assertEqual(at, written)
        quote = initiative._quote(dict(no=99, words=heading, author=None, happened_at=at, whole=True), "Handoff", 2400)
        self.assertIn("record time 2027-01-01T03:42:09+00:00", quote)
        self.assertIn(heading, quote)
        self.assertNotIn("by “", quote)

    def test_formatted_identifier_keeps_literal_search_and_gives_one_bounded_retry(self):
        from core.occurrences import reading
        self.files = {PATH: self.today("upgrade `027` complete")}
        self.produce(self.record)
        for role in ("mc", "cos"):
            lines, facts = reading.recall(self.record, role, "upgrade 027")
            self.assertEqual([], facts["listed"])
            self.assertIn("o-find:027 once", str(lines))
            _, hits = reading.recall(self.record, role, "027")
            self.assertTrue(hits["listed"])
            opened, _ = reading.one(self.record, role, hits["listed"][0])
            self.assertIn("upgrade `027` complete", str(opened))
            for phrase, offset in (("upgrade 027", 8), ("unknown 027 028", 0), ("unknown 027x", 0)):
                lines, _ = reading.recall(self.record, role, phrase, offset)
                self.assertNotIn("o-find:027", str(lines))

    def test_new_session_reopens_earlier_clearance_after_partial_rollback(self):
        """Separate sessions must recover changed evidence without carrying the first answer."""
        from core.occurrences import reading
        day = (NOW - timedelta(days=1)).strftime("%d %B %Y")
        self.files = {PATH: f"### Team · {day} · 08:00 Central\nHarbor staging window cleared for portal and scheduler.\n"}
        self.produce(self.record)
        for role in ("mc", "cos"):
            _, first = reading.recall(self.record, role, "Harbor")
            self.assertEqual(first["handoff_review"]["possible_evidence"], {"scope": [1]})
        # The final entry arrived before a delayed earlier observation.
        self.files[PATH] += (f"### Team · {day} · 09:10 Central\nHarbor scheduler rolled back to R6. Portal remains on R7.\n"
                            f"### Team · {day} · 09:00 Central\nHarbor portal and scheduler deployed R7.\n")
        self.produce(self.record)
        for role in ("mc", "cos"):
            fresh = Occurrences(self.connect)
            lines, second = reading.recall(fresh, role, "Harbor")
            review = second["handoff_review"]
            # A duplicate ingest can consume a sequence number. Verify event order against the originals.
            reversal, deployment, clearance = second["listed"]
            self.assertGreater(deployment, reversal)
            self.assertEqual(review["latest_dated_on_page"], [reversal])
            self.assertEqual(review["possible_evidence"], {"scope": [clearance], "reported change": [deployment],
                                                           "reversal": [reversal]})
            self.assertIn("deployed R7", str(reading.one(fresh, role, deployment)[0]))
            self.assertIn("window cleared", str(reading.one(fresh, role, clearance)[0]))
            self.assertEqual(review["effect"], "unverified")
            self.assertIn(f"reversal o-{reversal}", str(lines))
            original, _ = reading.one(fresh, role, reversal)
            self.assertIn("scheduler rolled back to R6", str(original))
            self.assertEqual(fresh.waiting(role)["total"], 0)

    def test_every_step_can_run_again_with_entries_there(self):
        """The production script runs all of them each time."""
        self.files = {PATH: self.today("zebra clearance")}
        self.produce(self.record)
        for name in sorted((ROOT / "core/occurrences/sql").glob("0*.sql")):
            if name.name[:3] in ("001", "002", "003", "004", "008", "012", "013"):
                with self.guard.cursor() as cur:
                    cur.execute(name.read_text())
        self.guard.commit()
        self.assertTrue(self.find("mc"))


if __name__ == "__main__":
    unittest.main()
