"""A decision note becomes a judgment linked to what it rested on and what came of it, the same for both partners, and a note
that comes again saying something else is held (cube slice 8 and contracts section 1). The database class needs a disposable
PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import timedelta
from pathlib import Path
import tempfile
import unittest

from tests.cube.test_obligations_and_status import DSN, NOW, Followed, ago

from core.caller_identity import items  # noqa: E402
from core.cube import judgments, passes, where  # noqa: E402
from core.mc_notes import register  # noqa: E402
from core.occurrences import reading  # noqa: E402

RID = "r-" + "ab12" * 6


class Marked(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def add(self, **kw):
        return register.add(str(self.root), **{**dict(by="claude-code", text="words"), **kw})

    def test_a_mark_is_kept_and_a_note_without_one_is_written_as_before(self):
        plain = self.add()
        self.assertFalse({"kind", "grounds", "outcome_of"} & set(plain))
        decided = self.add(kind="decision", grounds=[RID, plain["id"], RID])
        self.assertEqual((decided["kind"], decided["grounds"]), ("decision", [RID, plain["id"]]))
        self.assertEqual(self.add(outcome_of=decided["id"])["outcome_of"], decided["id"])
        self.assertTrue(register.verify(str(self.root))["ok"])

    def test_what_cannot_be_followed_is_refused(self):
        for bad in ({"kind": "idea"}, {"kind": "decision", "grounds": ["o-12"]}, {"kind": "decision", "grounds": ["the talk"]},
                    {"grounds": [RID]}, {"outcome_of": "o-12"}, {"kind": "lesson", "grounds": ["r-" + f"{n:024x}" for n in range(11)]}):
            with self.assertRaises(register.Refused, msg=str(bad)):
                self.add(**bad)
        self.assertEqual(register.all_notes(str(self.root)), [])

    def test_the_seal_covers_the_mark_and_an_older_note_seals_as_it_did(self):
        note = {"id": "n-1", "by": "codex", "at": "2026-12-31T00:00:00Z", "text": "x", "for": "remember"}
        seal = lambda **kw: items.note({**note, **kw}, "home")["attributes_sha256"]     # noqa: E731
        self.assertEqual(len({seal(), seal(kind="decision"), seal(kind="lesson"), seal(kind="decision", grounds=[RID]), seal(outcome_of="n-2")}), 5)
        self.assertEqual(seal(), items._digest({"for": "remember"}))


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Kept(Followed):
    migrations = Followed.migrations + ("core/occurrences/sql/010_judgments.sql",) * 2

    def setUp(self):
        super().setUp()
        self.addCleanup(self.sql, "TRUNCATE guild.judgments, guild.intake_held RESTART IDENTITY CASCADE")
        self.sql("TRUNCATE guild.judgments, guild.intake_held RESTART IDENTITY CASCADE")
        self.notes = []

    def request(self):
        return self.record.ingest("exchange", RID + ":ask", "", "message", author="claude-code", recipient="codex", happened_at=ago(60),
                                  body="ask words", relations={"request": RID, "entry": "ask"})["no"]

    def note(self, minutes_ago=10, **kw):
        at = NOW - timedelta(minutes=minutes_ago)
        n = {"id": f"n-{at:%Y%m%dT%H%M%SZ}-{len(self.notes):06x}", "at": f"{at:%Y-%m-%dT%H:%M:%SZ}", "by": "claude-code",
             "said_by": "robert", "for": "remember", "text": "words", "topic": "", "replaces": [], "ref": "", "host": "mac", **kw}
        self.notes.append(n)
        return n["id"]

    def bring(self, **kw):
        self.record.ingest_notes(self.notes)
        return passes.once(self.record, every_s=0, judged=True, **kw)["judgments"]

    def no(self, note):
        return self.sql("SELECT no FROM guild.occurrences WHERE source_id = %s", note)[0][0]

    def list(self, reader="mc", start=1):
        return reading.listed(self.record, reader, reading.parse("o-judgments")[1], start)

    def test_a_decision_note_becomes_a_judgment_linked_to_what_it_rests_on_and_what_came_of_it(self):
        ask = self.request()
        finding = self.note(30)
        decided = self.note(20, kind="decision", text="Use one gateway", grounds=[RID, finding, "r-" + "0" * 24])
        came = self.note(5, text="It held for a day", outcome_of=decided)
        self.note(4, text="We decided nothing here")
        self.assertEqual(self.bring(), {"judgments": 1, "grounds": 3, "grounds_found": 2, "outcomes": 1})
        self.assertEqual(self.bring(), {"judgments": 0, "grounds": 0, "grounds_found": 0, "outcomes": 0})
        (_, line), facts = self.list()
        self.assertEqual((facts["judgments"], facts["listed"]), (1, [self.no(decided)]))
        self.assertIn("decision of the owner, noted by Claude Code", line)
        self.assertIn("“Use one gateway”. Rests on " + ", ".join(f"o-{n}" for n in sorted((ask, self.no(finding))))
                      + f" and 1 that cannot be opened here. What came of it: o-{self.no(came)}.", line)
        self.assertEqual(self.list("cos")[0], self.list("mc")[0])
        self.assertTrue(any("marked it as a decision" in x for x in reading.one(self.record, "mc", self.no(decided))[0]))
        self.assertFalse(any("marked it" in x for x in reading.one(self.record, "mc", self.no(came))[0]))
        self.assertIn("nothing replaced: 1 (open o-judgments)", where.where("mc", self.record).text)

    def test_grounds_and_outcomes_that_arrive_in_the_other_order_are_still_joined(self):
        decided = self.note(20, kind="assessment", grounds=[RID])
        came = self.note(5, outcome_of=decided)
        first, self.notes = self.notes, self.notes[1:]
        self.assertEqual(self.bring()["outcomes"], 0)
        self.notes = first
        self.assertEqual((self.bring()["outcomes"], self.request() > 0, self.bring()["grounds_found"]), (1, True, 1))
        self.assertIn(f"What came of it: o-{self.no(came)}", self.list()[0][1])
        self.assertTrue(any("marked it as an assessment" in x for x in reading.one(self.record, "cos", self.no(decided))[0]))

    def test_one_that_was_replaced_no_longer_stands_and_stays_openable(self):
        old = self.note(20, kind="decision", text="Old choice")
        self.note(10, kind="decision", text="New choice", replaces=[old])
        self.bring()
        lines, facts = self.list()
        self.assertEqual(facts["judgments"], 1)
        self.assertNotIn("Old choice", str(lines))
        self.assertTrue(reading.one(self.record, "mc", self.no(old))[0])

    def test_what_a_partner_may_not_see_is_not_named(self):
        finding = self.note(30, text="secret finding")
        decided = self.note(20, kind="decision", grounds=[finding])
        came, later = self.note(5, outcome_of=decided), self.note(4, text="hidden change", replaces=[decided])
        self.bring()
        for hidden in (finding, came, later):
            self.sql("UPDATE guild.occurrences SET readers = '{cos}' WHERE source_id = %s", hidden)
        (_, line), _ = self.list("mc")
        for number in (self.no(finding), self.no(came), self.no(later)):
            self.assertNotIn(f"o-{number}", line)
        self.assertIn("1 that cannot be opened here. No outcome is on record.", line)
        self.assertIn("Whether it still stands cannot be said here.", line)
        self.assertEqual(self.list("cos")[1]["judgments"], 0)              # they may see that it was replaced
        self.sql("UPDATE guild.occurrences SET readers = '{cos}' WHERE source_id = %s", decided)
        self.assertEqual(self.list("mc")[1]["judgments"], 0)
        self.assertNotIn("o-judgments", where.where("mc", self.record).text)

    def test_the_list_goes_on_where_it_stopped_and_an_empty_one_does_not_say_nothing_was_decided(self):
        self.assertIn("That does not mean none was made", self.list()[0][0])
        for n in range(12):
            self.note(n + 1, kind="lesson")
        self.bring()
        self.assertIn("(2 more: open o-judgments again with start 11.)", self.list()[0][-1])
        self.assertIn("with offset 11.", self.list("cos")[0][-1])
        self.assertEqual(len(self.list(start=11)[1]["listed"]), 2)

    def test_a_note_that_comes_again_saying_anything_else_is_held_and_the_first_stays(self):
        one = self.note(kind="decision", text="first words")
        self.bring()
        self.bring()
        self.assertEqual(self.sql("SELECT count(*) FROM guild.intake_held")[0][0], 0)
        for change, named in (({"text": "other words"}, ["body_sha256"]), ({"by": "codex"}, ["author"]), ({"at": "2026-12-01T00:00:00Z"}, ["happened_at"]),
                              ({"said_by": "codex"}, ["relations"]), ({"kind": "lesson"}, ["relations"])):
            self.sql("TRUNCATE guild.intake_held")
            for _ in range(2):                                               # the sync repeats; it is kept once
                self.assertEqual(self.record.ingest_notes([{**self.notes[0], **change}]), 0)
            self.assertEqual(self.sql("SELECT source_id, differs FROM guild.intake_held"), [(one, named)], change)
        self.assertEqual(self.sql("SELECT body, author FROM guild.occurrences WHERE source = 'note'"), [("first words", "claude-code")])


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class OwnersWords(Followed):
    def say(self, request, entry, author, minutes_ago, body, to="claude-code"):
        return self.record.ingest("exchange", f"{request}:{entry}", "", "message", author=author, recipient=to, happened_at=ago(minutes_ago),
                                  body=body, relations={"request": request, "entry": entry})["no"]

    def fill(self):
        self.asked = self.say("r-1", "ask", "claude-code", 300, "Please clear the staging hold on the mediation package", "codex")
        self.cleared = self.say("r-2", "result", "codex", 100, "The hold on the mediation package is lifted; staging may proceed")
        for n in range(20):
            self.say(f"r-x{n}", "ask", "grok", 50 + n, f"Unrelated staging work on the phone menu {n}")

    def test_the_owners_words_bring_the_answer_that_came_on_another_request_first(self):
        self.fill()
        got = where.where("mc", self.record, owner_words="Is the hold on the mediation package still there?")
        self.assertEqual([r["no"] for r in where.mentioned(self.record, "mc", "is the mediation package hold lifted", where.datetime.now(where.timezone.utc))],
                         [self.cleared, self.asked])
        self.assertIn("share words with the owner's message", got.text)
        self.assertLess(got.text.index(f"o-{self.cleared}"), got.text.index(f"o-{self.asked}"))
        self.assertIn(f"o-{self.cleared}", got.refs)

    def test_ordinary_talk_brings_nothing_and_neither_partner_gets_more_than_the_other(self):
        self.fill()
        now = where.datetime.now(where.timezone.utc)
        for words in ("", "Good morning, how are you today?", "what is the status", "staging", None):
            self.assertEqual(where.mentioned(self.record, "mc", words, now), [], words)
        words = "mediation package hold"
        self.assertEqual(*([r["no"] for r in where.mentioned(self.record, reader, words, now)] for reader in ("mc", "cos")))
        self.sql("UPDATE guild.occurrences SET readers = '{cos}' WHERE no = %s", self.cleared)
        self.assertEqual([r["no"] for r in where.mentioned(self.record, "mc", words, now)], [self.asked])

    def test_part_of_a_word_or_a_small_part_of_the_question_chooses_nothing_and_the_newer_of_two_comes_first(self):
        self.fill()
        now = where.datetime.now(where.timezone.utc)
        chosen = lambda words: [r["no"] for r in where.mentioned(self.record, "mc", words, now)]          # noqa: E731
        self.say("r-3", "result", "codex", 90, "The acceptable cookbook of mediations")
        self.assertEqual(chosen("Can you book me a table"), [])
        self.assertEqual(chosen("mediation package dinner tomorrow restaurant garden evening flowers"), [])
        self.assertEqual(chosen("the mediation packages"), [])                 # a longer form is another word; the entry's own plural is not
        old = self.say("r-4", "result", "codex", 60 * 24 * 9, "The hold on the mediation package is lifted; staging may proceed")
        self.assertEqual(chosen("mediation package hold lifted")[0], self.cleared)
        self.assertIn(old, chosen("mediation package hold lifted"))

    def test_quoting_an_entry_does_not_hand_it_over(self):
        self.fill()
        got = where.where("mc", self.record, owner_words="mediation package hold", preview=True)
        got.settle(True)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed")[0][0], 0)


if __name__ == "__main__":
    unittest.main()
