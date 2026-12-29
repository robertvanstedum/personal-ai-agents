"""Central information flow, steps A and 0 (INIT-2026-0038) on a disposable PostgreSQL (MC_BINDING_TEST_DSN, an
mc12_test_* database): an exchange reaches the record whole and once, a partner's place moves only by what it was
handed, and who may see a row is decided in the database."""
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.occurrences import reading, told  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402
from core.supervision.store import Store  # noqa: E402

RID = "r-" + "cd34" * 6


def exchange(event="ask", text="words", at=None, whole=True, **more):
    out = {"request_id": more.pop("request_id", RID), "event_id": event, "kind": "ask" if event == "ask" else more.pop("kind", "result"),
           "actor": more.pop("actor", "claude-code"), "to": more.pop("to", "codex"),
           "at": (at or datetime.now(timezone.utc)).timestamp(), "text": text}
    if whole:
        out.update(chars=len(text), sha256=hashlib.sha256(text.encode()).hexdigest(), cut=False, **more)
    return out


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class OccurrencesFlow(PostgresFixture, unittest.TestCase):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/supervision/sql/002_grok_and_exchanges.sql",
                  "core/supervision/sql/005_exchanges_whole.sql", "core/occurrences/sql/001_occurrences.sql")

    def setUp(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.occurrence_handed, guild.occurrence_opened, guild.occurrence_readers, "
                        "guild.occurrence_sources, guild.occurrences, guild.supervision_exchanges RESTART IDENTITY CASCADE")
        self.guard.commit()
        self.sync, self.record = Store(self.connect), Occurrences(self.connect)

    def report(self, *entries):
        return self.sync.worker({"phase": "report", "exchanges": list(entries)})

    def sql(self, text, *args):
        with self.guard.cursor() as cur:
            cur.execute(text, args)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def test_migrations_run_twice(self):
        for name in self.migrations[2:]:
            self.sql((ROOT / name).read_text())
        self.assertTrue(self.record.ready())

    def test_a_long_exchange_arrives_whole_and_once(self):
        text = "The second finding is at the very end. " * 60 + "LAST-WORD-7f3a"          # 2,354 characters
        self.report(exchange(text=text, rel={"thread": "T-00a4cc93"}))
        self.report(exchange(text=text, rel={"thread": "T-00a4cc93"}))                   # the Mac repeats a pass
        self.assertEqual((self.record.ingest_exchanges(), self.record.ingest_exchanges()), (1, 0))
        waiting = self.record.waiting("mc")
        self.assertEqual(waiting["total"], 1)
        lines, facts = reading.one(self.record, "mc", waiting["rows"][0]["no"])
        self.assertTrue(facts["whole"] and facts["characters"] == len(text))
        self.assertTrue(any(line == text for line in lines))
        self.assertEqual(waiting["rows"][0]["relations"]["thread"], "T-00a4cc93")
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_opened WHERE reader = 'mc'")[0][0], 1)

    def test_a_row_once_stored_cut_is_replaced_by_its_whole_copy_not_edited(self):
        text = "q" * 700
        self.report(exchange(text=text[:600], whole=False))                              # the older sync
        self.assertEqual(self.record.ingest_exchanges(), 1)
        cut = self.record.waiting("mc")["rows"][0]
        self.assertFalse(cut["whole"])
        self.report(exchange(text=text))
        self.assertEqual(self.record.ingest_exchanges(), 1)
        rows = sorted(self.record.waiting("mc")["rows"], key=lambda r: r["no"])
        self.assertEqual([(r["whole"], r["body_chars"]) for r in rows], [(False, 600), (True, 700)])
        self.assertEqual(rows[1]["relations"]["replaces"], rows[0]["no"])
        self.report(exchange(text="changed later"))                                      # a whole row is never overwritten
        self.assertEqual(self.sql("SELECT length(text) FROM guild.supervision_exchanges")[0][0], 700)

    def test_a_place_moves_only_by_what_was_handed(self):
        for i in range(3):
            self.report(exchange(event=f"{i:08x}", text=f"result {i}", request_id="r-" + f"{i:04x}" * 6))
        self.record.ingest_exchanges()
        self.record.heard("mac-sync")
        block = told.turn("cos", record=self.record)
        self.assertIn("result 2", block.text)
        block.settle(False)                                                              # the turn failed
        self.assertEqual(self.record.waiting("cos")["total"], 3)
        told.turn("cos", record=self.record).settle(True)
        self.assertEqual(self.record.waiting("cos")["total"], 0)
        self.assertEqual(self.record.waiting("mc")["total"], 3)                          # each partner has its own place
        self.assertIsNone(told.turn("cos", record=self.record))                          # nothing new, Mac heard from

    def test_who_may_see_a_row_is_decided_in_the_database(self):
        self.report(exchange(text="for both"), exchange(event="0000aaaa", text="private to one", request_id="r-" + "ee55" * 6))
        self.record.ingest_exchanges()
        private = self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE body = 'private to one' RETURNING no")[0][0]
        self.assertEqual([r["no"] for r in self.record.waiting("cos")["rows"] if r["no"] == private], [])
        self.assertEqual(self.record.waiting("cos")["total"], 1)
        with self.assertRaises(LookupError):
            reading.one(self.record, "cos", private)
        self.assertEqual(self.record.hand("cos", [private]), 0)                          # cannot be marked for her either
        self.assertEqual(reading.one(self.record, "mc", private)[1]["occurrence"], private)

    def test_notes_and_files_first_connection_is_baseline_and_later_ones_are_news(self):
        old = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        new = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        notes = [{"id": "n-20261226T100000Z-aaaaaa", "at": old, "by": "codex", "said_by": "codex", "for": "remember", "topic": "old", "text": "old"},
                 {"id": "n-20261229T205900Z-bbbbbb", "at": new, "by": "claude-code", "said_by": "robert", "for": "remember",
                  "topic": "approved", "text": "The owner approved the build."}]
        self.assertEqual((self.record.ingest_notes(notes), self.record.ingest_notes(notes)), (2, 0))
        files = [{"path": "initiatives/INIT-1/PLAN.md", "rev": "r1", "size": 10, "hash": "a" * 64, "ref": "wf1-" + "0" * 24,
                  "client_modified": "2026-12-29T20:00:00Z"}]
        self.assertEqual(self.record.ingest_files(files, 1798578000.0), 1)               # what the copy held when connected
        files[0] = dict(files[0], rev="r2", client_modified=new)
        self.assertEqual((self.record.ingest_files(files), self.record.ingest_files(files)), (1, 0))
        rows = self.record.waiting("mc")["rows"]
        self.assertEqual(sorted((r["source"], r["revision"]) for r in rows), [("file", "r2"), ("note", "")])
        note = next(r for r in rows if r["source"] == "note")
        self.assertEqual((note["author"], note["relations"]["said_by"]), ("claude-code", "robert"))   # carrier and whose word, apart
        lines, _ = reading.one(self.record, "mc", next(r["no"] for r in rows if r["source"] == "file"))
        self.assertIn("working-files lookup", lines[1])
        self.assertIn("working-files", self.record.sources())

    def test_a_backlog_that_arrives_in_several_passes_is_history_not_news(self):
        week = datetime.now(timezone.utc) - timedelta(days=5)
        for i in range(4):                                                               # two passes of an old backlog
            self.report(exchange(event=f"{i:08x}", text=f"old {i}", at=week + timedelta(minutes=i), request_id="r-" + f"{i:04x}" * 6))
            if i == 1:
                self.record.ingest_exchanges()
        self.report(exchange(event="0000ffff", text="written just now", request_id="r-" + "ff00" * 6))
        self.record.ingest_exchanges()
        waiting = self.record.waiting("mc")
        self.assertEqual((waiting["total"], waiting["rows"][0]["excerpt"]), (1, "written just now"))
        old = self.sql("SELECT no FROM guild.occurrences WHERE body = 'old 3'")[0][0]
        self.assertEqual(reading.one(self.record, "mc", old)[1]["occurrence"], old)      # history is still openable

    def test_something_written_while_the_mac_was_away_is_news_when_it_arrives(self):
        self.record.waiting("cos")                                                       # she has started reading
        away = datetime.now(timezone.utc) - timedelta(hours=6)
        self.report(exchange(text="written during the gap", at=away))
        self.record.ingest_exchanges()
        self.record.heard("mac-sync")
        block = told.turn("cos", record=self.record)
        self.assertIn("written during the gap", block.text)
        self.assertRegex(block.text, r"\d\d:\d\d, arrived \d\d:\d\d")

    def test_what_was_just_written_stands_in_front_of_a_backlog_brought_later(self):
        now = datetime.now(timezone.utc)
        self.report(exchange(text="written a minute ago", at=now - timedelta(minutes=1)))
        self.record.ingest_exchanges()
        self.report(exchange(event="0000bbbb", text="from this morning, brought late", at=now - timedelta(hours=7),
                             request_id="r-" + "bb11" * 6))
        self.record.ingest_exchanges()
        self.assertEqual([r["excerpt"] for r in self.record.waiting("mc")["rows"]],
                         ["written a minute ago", "from this morning, brought late"])

    def test_listing_what_was_not_shown_hands_it(self):
        for i in range(25):
            self.report(exchange(event=f"{i:08x}", text=f"result {i}", request_id="r-" + f"{i:04x}" * 6))
        self.record.ingest_exchanges()
        lines, facts = reading.unshown(self.record, "mc")
        self.assertEqual((facts["waiting"], len(facts["listed"])), (25, 20))
        self.assertEqual(self.record.waiting("mc")["total"], 5)
        self.assertIn("(5 more", lines[-1])


if __name__ == "__main__":
    unittest.main()
