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
