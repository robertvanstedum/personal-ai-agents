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


    def test_request_evidence_is_reader_scoped_and_never_opens_a_link(self):
        other = RID[:-1] + "a"
        self.report(exchange(), exchange("aaaaaaaa", kind="receipt"),
                    exchange("bbbbbbbb", kind="result", text="private-marker"),
                    exchange(request_id=other))
        self.record.ingest_exchanges()
        self.sql("UPDATE guild.occurrences SET readers = ARRAY['mc'] WHERE relations->>'entry' = 'result'")
        ids = {row["relations"]["entry"]: row["no"] for row in self.record.waiting("mc")["rows"]
               if row["relations"]["request"] == RID}
        for reader, expected in (("mc", [ids["result"], ids["receipt"]]), ("cos", [ids["receipt"]])):
            lines, facts = reading.one(self.record, reader, ids["ask"])
            self.assertEqual(facts["related"], expected)
            self.assertNotIn("private-marker", "\n".join(lines))
            self.assertEqual(self.sql("SELECT no FROM guild.occurrence_opened WHERE reader=%s", reader), [(ids["ask"],)])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed"), [(0,)])
        self.record.hand("mc", list(ids.values()))
        lines, facts = reading.one(self.record, "mc", ids["result"])
        self.assertEqual(facts["related"], [ids["ask"], ids["receipt"]])
        self.assertIn("may describe a blocker", "\n".join(lines))

    def test_follow_one_request_past_the_eight_reference_limit(self):
        when = datetime.now(timezone.utc)
        self.report(exchange(text="x"*600, whole=False))
        self.record.ingest_exchanges()
        old = self.record.waiting("mc")["rows"][0]["no"]
        self.report(exchange(text="x"*700))
        self.report(*(exchange(f"{i:08x}", kind="progress", text=f"body {i}",
                               at=when - timedelta(minutes=i+1)) for i in range(10)))
        self.report(exchange(request_id="r-"+"cd34"*5+"abcd", text="unrelated"))
        self.record.ingest_exchanges()
        ids = dict(self.sql("SELECT body,no FROM guild.occurrences"))
        ref = reading.parse(f"o-follow:{old}")[0]
        self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE body = 'body 0'")
        for who, cursor in (("cos", "offset 8"), ("mc", "start 9")):
            lines, first = reading.one(self.record, who, ref)
            self.assertIn(cursor, str(lines))
            self.assertIn("…", str(lines))
            self.assertTrue(first["more"])
            _, last = reading.one(self.record, who, ref, 8)
            self.assertFalse(last["more"])
            expected = [ids["x"*700]] + [ids[f"body {i}"] for i in range(int(who == "cos"), 10)]
            self.assertEqual(first["listed"] + last["listed"], expected)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_opened"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed"), [(0,)])
        self.assertIn(f"o-follow:{old}", str(reading.one(self.record, "mc", old)[0]))
        self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE no = %s", old)
        self.assertEqual(reading.one(self.record, "cos", ref, 8),
                         reading.one(self.record, "cos", reading.Follow(999999), 8))
        self.assertFalse(self.record.follow("cos", old))

    def test_pending_prioritises_visible_decisions_and_rechecks_access(self):
        now = datetime.now(timezone.utc)
        reqs = ["r-" + format(n, "024x") for n in range(1, 12)]
        self.report(*(exchange(request_id=rid, at=now) for rid in reqs))
        self.report(exchange("00000001", request_id=reqs[0], kind="needs_you", at=now-timedelta(minutes=1)),
                    exchange("00000002", request_id=reqs[1], kind="cancel"),
                    exchange("00000003", request_id=reqs[2], kind="result", text="hidden"),
                    exchange("00000004", request_id=reqs[3], kind="result", at=now),
                    exchange("00000005", request_id=reqs[3], kind="progress", at=now+timedelta(seconds=1)))
        self.record.ingest_exchanges()
        self.sql("UPDATE guild.occurrences SET readers='{mc}' WHERE body='hidden'")
        ref, _ = reading.parse("o-pending")
        for who, count, cursor in (("mc", 9, "start 9"), ("cos", 10, "offset 8")):
            lines, first = reading.one(self.record, who, ref)
            _, last = reading.one(self.record, who, ref, 8)
            self.assertTrue(first["more"])
            self.assertIn(cursor, str(lines))
            self.assertEqual(len(set(first["listed"] + last["listed"])), count)
            self.assertFalse(last["more"])
            self.assertNotIn("hidden", str(lines))
            self.assertEqual([r["after_result"] for r in first["follow_up"][:2]], [False, True])
            self.assertIn("needs you", str(lines[2]))
            self.assertIn("o-follow:", str(lines[2]))
        self.sql("UPDATE guild.occurrences SET readers='{mc}' WHERE relations->>'request'=%s", reqs[0])
        self.assertNotIn(reqs[0], str(reading.one(self.record, "cos", ref)))
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_opened"), [(0,)])

    def test_pending_never_infers_reopening_from_a_tie_or_an_undated_result(self):
        now = datetime.now(timezone.utc)
        self.report(exchange(), exchange("11111111", kind="result", at=now),
                    exchange("22222222", kind="needs_you", at=now))
        self.record.ingest_exchanges()
        self.assertEqual(self.record.pending("mc"), [])
        self.sql("UPDATE guild.occurrences SET happened_at=NULL WHERE relations->>'entry'='result'")
        self.assertEqual(self.record.pending("mc"), [])
        with self.assertRaises(ValueError):
            self.record.pending("mc", True)

    def test_full_revision_preferred_and_history_bounded(self):
        self.report(exchange(text="x"*600, whole=False))
        self.record.ingest_exchanges()
        old = self.record.waiting("mc")["rows"][0]["no"]
        self.report(exchange(text="x"*700))
        self.report(*(exchange(f"{i:08x}", kind="progress") for i in range(12)))
        self.report(exchange("ffffffff", kind="result"))
        self.record.ingest_exchanges()
        rows = self.record.waiting("mc")["rows"]
        latest = {r["relations"]["entry"]: r["no"] for r in rows if r["no"] != old}
        lines, facts = reading.one(self.record, "mc", latest["progress"])
        self.assertEqual(facts["related"][:2], [latest["ask"], latest["result"]])
        self.assertNotIn(old, facts["related"])
        self.assertEqual(len(facts["related"]), 8)
        self.assertTrue(facts["more_related"])
        self.assertIn(latest["ask"], reading.one(self.record, "cos", old)[1]["related"])
        self.sql("UPDATE guild.occurrences SET readers = ARRAY['mc'] WHERE no = %s", old)
        for reader in ("mc", "cos"):
            lines, _ = reading.one(self.record, reader, latest["ask"])
            self.assertEqual(f"It is the fuller copy of o-{old}." in lines, reader == "mc")

    def test_both_partner_read_paths_follow_a_reference_without_opening_the_reply(self):
        from unittest.mock import patch
        from core.mc_tools import agent_notes_read
        from domains.cos import tool_listener
        self.report(exchange(), exchange("aabbccdd", kind="result", text="x"*12001))
        self.record.ingest_exchanges()
        ids = {r["relations"]["entry"]: r["no"] for r in self.record.waiting("mc")["rows"]}
        with patch("core.occurrences.enabled", return_value=True), patch("core.occurrences.record", return_value=self.record):
            message, data = agent_notes_read.occurrence(f"o-{ids['ask']}")
            cos = tool_listener._occurrence((ids["ask"], False), 0).get_json()
            for text, facts in ((message, data), (cos["message"], cos["data"])):
                self.assertIn(f"o-{ids['result']}", text)
                self.assertEqual(facts["related"], [ids["result"]])
            self.assertEqual(self.sql("SELECT DISTINCT no FROM guild.occurrence_opened"), [(ids["ask"],)])
            for start in (0, 12000):
                mc = agent_notes_read.occurrence(f"o-{ids['result']}", start=start+1)[1]
                cos = tool_listener._occurrence((ids["result"], False), start).get_json()["data"]
                for facts in (mc, cos):
                    self.assertEqual(facts["shown_from"], start)
                    self.assertEqual("related" in facts, start == 0)
                    self.assertEqual(facts["shown_to"], min(start+12000, 12001))


    def test_partner_recovers_a_request_from_words_after_new_items_are_exhausted(self):
        """An older exchange stays discoverable after both readers have answered. Only the opened original is logged."""
        from unittest.mock import patch
        from core.mc_tools import agent_notes_read
        from domains.cos import tool_listener
        self.report(exchange(text="prefix" * 170 + " TEST FRAGMENT"), exchange("abba8822", kind="result"))
        self.record.ingest_exchanges()
        self.record.heard("mac-sync")
        ids = {row["relations"]["entry"]: row["no"] for row in self.record.waiting("mc")["rows"]}
        for reader in ("mc", "cos"):
            self.record.hand(reader, list(ids.values()))
            self.assertEqual(0, self.record.waiting(reader)["total"])
        with patch("core.occurrences.enabled", return_value=True), patch("core.occurrences.record", return_value=self.record):
            query = "o-find:test fragment"
            mc = agent_notes_read.occurrence(query)
            cos = tool_listener._occurrence(reading.parse(query), 0).get_json()
            for message, facts in (mc, (cos["message"], cos["data"])):
                self.assertIn("TEST FRAGMENT", message)
                self.assertTrue(facts["preview_only"])
                self.assertEqual(facts["listed"], [ids["ask"]])
            self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_opened"), [(0,)])
            for reader in ("mc", "cos"):
                lines, facts = reading.one(self.record, reader, ids["ask"])
                self.assertEqual(facts["related"], [ids["result"]])
                self.assertIn("TEST FRAGMENT", lines[-1])
                self.assertEqual(self.record.waiting(reader)["total"], 0)

    def test_recall_filters_before_paging_and_returns_no_file_or_hidden_hint(self):
        when = datetime.now(timezone.utc)
        for index in range(10):
            self.report(exchange(f"{index:08x}", text=f"body {index}", at=when - timedelta(minutes=index)))
        self.record.ingest_exchanges()
        hidden = self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE body IN ('body 0','body 9') RETURNING no")
        self.record.ingest_files([dict(path="body secret", rev="v1", size=1, hash="b"*64, ref="r", client_modified="")])
        lines, out = reading.recall(self.record, "cos", "")
        self.assertEqual(len(out["listed"]), 8)
        self.assertFalse(out["more"])
        self.assertFalse(set(out["listed"]) & {row[0] for row in hidden})
        self.assertNotIn("secret", str(lines))
        self.assertIn("unknown", lines[0])
        self.assertNotIn("body 0", str(lines))
        lines, one = reading.recall(self.record, "mc", "body")
        self.assertTrue(one["more"])
        self.assertIn("start 9", lines[-1])
        _, two = reading.recall(self.record, "mc", "body", 8)
        self.assertEqual(len(two["listed"]), 2)
        self.assertFalse(set(one["listed"]) & set(two["listed"]))
        self.assertEqual(reading.recall(self.record, "cos", "body 0")[1]["listed"], [])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_opened"), [(0,)])
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_readers"), [(0,)])
        with self.assertRaises(ValueError):
            self.record.recall("guest", "")

    def test_recall_finds_authorised_corrections_without_repeating_the_old_phrase(self):
        older = {"id": "n-20261201T100000Z-aaaaaa", "at": "2026-12-01T10:00:00Z", "by": "codex",
                 "topic": "first topic", "text": "prior wording"}
        newer = dict(older, id="n-20261202T100000Z-bbbbbb", at="2026-12-02T10:00:00Z",
                     topic="second topic", text="revised terms", replaces=[older["id"]])
        self.record.ingest_notes([older, newer])
        first, = reading.recall(self.record, "mc", "first topic")[1]["listed"]
        second, = reading.recall(self.record, "mc", "revised")[1]["listed"]
        self.assertEqual(self.record.waiting("mc")["total"], 0)
        self.assertEqual(reading.one(self.record, "mc", first)[1]["note_links"],
                         [dict(occurrence=second, direction="replacement")])
        self.assertEqual(reading.one(self.record, "cos", second)[1]["note_links"],
                         [dict(occurrence=first, direction="earlier")])
        self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE no = %s", first)
        lines, facts = reading.one(self.record, "cos", second)
        self.assertNotIn("note_links", facts)
        self.assertNotIn(older["id"], str(lines))
        self.assertNotIn(f"o-{first}", str(lines))
        self.assertEqual(reading.recall(self.record, "cos", "prior")[1]["listed"], [])

    def test_recall_literal_and_latest_visible_revision_only(self):
        self.report(exchange(text="a"*600, whole=False))
        self.record.ingest_exchanges()
        original = self.record.waiting("mc")["rows"][0]["no"]
        self.report(exchange(text="a"*600 + " tail [marker] “one”\nline"))
        self.record.ingest_exchanges()
        latest, = reading.recall(self.record, "mc", "aaa")[1]["listed"]
        self.assertNotEqual(original, latest)
        self.sql("UPDATE guild.occurrences SET readers = '{mc}' WHERE no = %s", latest)
        self.assertEqual(reading.recall(self.record, "cos", "aaa")[1]["listed"], [original])
        self.assertEqual(reading.recall(self.record, "cos", "tail")[1]["listed"], [])
        lines, facts = reading.recall(self.record, "mc", "tail")
        self.assertNotIn("[marker]", str(lines))
        self.assertNotIn("“one”", str(lines))
        self.assertEqual(facts["listed"], [latest])
        self.assertEqual(reading.recall(self.record, "mc", "%_")[1]["listed"], [])
        self.assertEqual(reading.recall(self.record, "mc", RID)[1]["listed"], [latest])


    def test_a_correction_with_older_clock_is_not_lost_among_predecessors(self):
        previous = [dict(id=f"n-20261201T100000Z-{i:06x}", at="2026-12-02T10:00:00Z",
                         by="codex", text="old") for i in range(10)]
        current = dict(id="n-20261201T100000Z-111111", at="2026-12-03T10:00:00Z", by="mc",
                       text="middle", replaces=[r["id"] for r in previous])
        corrected = dict(id="n-20261201T100000Z-222222", at="2026-12-01T10:00:00Z", by="mc",
                         text="changed", replaces=[current["id"]])
        self.record.ingest_notes([*previous, current, corrected])
        middle, = reading.recall(self.record, "cos", "middle")[1]["listed"]
        lines, facts = reading.one(self.record, "cos", middle)
        self.assertEqual(len(facts["note_links"]), 8)
        self.assertEqual(facts["note_links"][0]["direction"], "replacement")
        self.assertIn("More visible notes", "\n".join(lines))

    def test_initiative_owner_context(self):
        from unittest.mock import patch
        from core.occurrences import initiative
        from core import occurrences
        import os

        def item(i, words, **extra):
            return dict({"id": f"note-{i}", "at": f"2026-01-01T00:00:0{i}Z", "by": "writer",
                         "said_by": "robert", "ref": "planning: INIT-2026-0007 notes", "text": words}, **extra)

        self.record.ingest_notes([item(1,"prior"), item(2,"later",replaces=["note-1"]),
                                  item(3,"hidden"), item(4,"other",said_by="builder"),
                                  item(5,"[danger]\n"+"a"*920), item(6,"wrong",ref="INIT-2026-00070")])
        self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE source_id='note-3'")
        with patch.dict(os.environ, MINIMOI_ENV="staging"), patch.object(occurrences,"enabled",return_value=True), \
                patch.object(occurrences,"record",return_value=self.record):
            answer = initiative.briefing("cos","How is initiative 7?")
            self.assertIn("later", answer)
            self.assertIn("excerpt", answer)
            self.assertNotIn("[danger]", answer)
            self.assertTrue(all(x not in answer for x in ("hidden","prior","wrong","other")))
            self.assertIn("hidden", initiative.briefing("mc","INIT-2026-0007"))
            self.record.ingest_notes([item(7,"ambiguous",ref="INIT-2025-0007 and INIT-2024-0007")])
            self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE source_id <> 'note-7'")
            self.assertFalse(initiative.briefing("cos","initiative 7"))
            self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc','cos'] WHERE source_id <> 'note-3'")
            self.assertIn("later", initiative.briefing("cos","INIT-2026-0007"))
        for table in ("occurrence_handed", "occurrence_opened"):
            self.assertFalse(self.sql("SELECT * FROM guild."+table))


    def test_topic_matches_reader_visible_current_titles_only(self):
        from unittest.mock import patch
        from core.occurrences import initiative
        from core import occurrences
        import os
        def item(i,title,project,**more):
            return dict(id=f"unit-{i}", at=f"2026-01-01T00:00:0{i}Z", by="builder", text=f"body-{i}",
                        said_by="robert",ref=f"INIT-2026-{project:04d}",topic=title,**more)

        self.record.ingest_notes([item(1,"orchard routes",8),item(2,"orchard",7),item(3,"maple",7),
                                  item(4,"maple orchard",9),item(5,"cedar",7),item(6,"orchard",7,replaces=["unit-2"])])
        self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE source_id='unit-4'")
        with patch.dict(os.environ,MINIMOI_ENV="staging"),patch.object(occurrences,"enabled",return_value=True), \
                patch.object(occurrences,"record",return_value=self.record):
            query="What did we decide about maple orchard?"
            self.assertFalse(initiative.briefing("mc",query))
            self.assertFalse(initiative.briefing("mc","Where is maple orchard cedar?"))
            self.record.ingest_notes([item(7,"birch",7)])
            unique=initiative.briefing("mc","Where is maple orchard cedar birch?")
            self.assertIn("INIT-2026-0007",unique)
            self.assertNotIn("INIT-2026-0009",unique)
            cos=initiative.briefing("cos",query)
            self.assertIn("Inferred",cos)
            self.assertIn("body-3",cos)
            self.assertIn("body-6",cos)
            self.assertTrue(all(f"body-{n}" not in cos for n in [1,2,4,5]))
            self.assertFalse(initiative.briefing("cos","Where do initiative 7 and initiative 8 stand on maple orchard?"))
            self.assertIn("body-4",initiative.briefing("mc","What is initiative 9 doing about maple orchard?"))
            self.assertFalse(self.sql("SELECT * FROM guild.occurrence_handed"))
            self.assertFalse(self.sql("SELECT * FROM guild.occurrence_opened"))

    def test_only_complete_visible_return_can_supply_deployment_evidence(self):
        from unittest.mock import patch
        from core.occurrences import initiative
        from core import occurrences
        import os
        now = datetime.now(timezone.utc)
        result = "Staging portal deployed " + "a1" * 20
        self.report(exchange(text="check staging", at=now-timedelta(minutes=4)),
                    exchange("00aaa002", text=result, actor="codex", to="claude-code", at=now-timedelta(minutes=2)))
        self.record.ingest_exchanges()
        self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE relations->>'entry'='result'")
        query = "What is the latest exchange between Codex and Claude Code?"
        with patch.dict(os.environ, MINIMOI_ENV="staging"), patch.object(occurrences, "enabled", return_value=True), \
                patch.object(occurrences, "record", return_value=self.record), \
                patch.object(initiative, "delivery_check", return_value=["host observation"]) as compare:
            self.assertNotIn("host observation", initiative.briefing("cos", query))
            compare.assert_not_called()
            self.assertIn("host observation", initiative.briefing("mc", query))
            self.assertEqual(compare.call_args.args, ("mc", result))
            self.assertFalse(self.sql("SELECT * FROM guild.occurrence_opened"))

    def test_latest_exchange_keeps_request_identity_and_filters_each_event(self):
        from unittest.mock import patch
        from core.occurrences import initiative
        from core import occurrences
        import os
        now = datetime.now(timezone.utc)
        self.report(exchange(text="check original",at=now-timedelta(minutes=6)),
                    exchange("00aaa001",text="earlier block",kind="progress",actor="codex",to="claude-code",at=now-timedelta(minutes=4)),
                    exchange("00aaa002",text="latest return",actor="codex",to="claude-code",at=now-timedelta(minutes=3)))
        self.record.ingest_exchanges()
        self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE body='latest return'")
        with patch.dict(os.environ,MINIMOI_ENV="staging"),patch.object(occurrences,"enabled",return_value=True), \
                patch.object(occurrences,"record",return_value=self.record):
            query="What is the latest exchange between Codex and Claude Code?"
            mc,cos=[initiative.briefing(a,query) for a in ("mc","cos")]
            self.assertIn(f"Request reference {RID}.", mc)
            self.assertIn(f"Request reference {RID}.", cos)
            self.assertEqual(mc.closing_note(), "")
            self.assertEqual(cos.closing_note(), "")
            self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc','cos'] WHERE body='latest return'")
            notice = cos.closing_note()
            self.assertIn("result was reported", notice)
            self.assertNotIn("latest return", notice)
            self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE body='latest return'")
            self.assertIn("check original",mc)
            self.assertIn("latest return",mc)
            self.assertNotIn("earlier block",mc)
            self.assertIn("earlier block",cos)
            self.assertNotIn("latest return",cos)
            self.assertFalse(initiative.briefing("mc","what is the latest exchange with Codex?"))
            self.assertFalse(self.sql("SELECT * FROM guild.occurrence_opened"))
            for who, event in (("claude-code","00aaa003"), ("robert","00aaa004")):
                self.report(exchange(event,text="",kind="cancel",actor=who,to="claude-code",at=now))
                self.record.ingest_exchanges()
                cancel=initiative.briefing("cos",query)
                self.assertIn("cancelled",cos.closing_note())
                self.assertIn("Cancelled request",cancel)
                self.assertIn(f"by “{who}”",cancel)
                self.assertNotIn("earlier block",cancel)
                self.sql("UPDATE guild.occurrences SET readers=ARRAY['mc'] WHERE relations->>'entry'='cancel'")
                self.assertIn("earlier block",initiative.briefing("cos",query))
            self.sql("UPDATE guild.occurrences SET readers=ARRAY['cos'] WHERE body='check original'")
            self.assertFalse(initiative.briefing("mc",query))
            self.assertIn("could not confirm",mc.closing_note())

if __name__ == "__main__":
    unittest.main()
