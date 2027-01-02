"""How things stand, the same for both partners, with unknown never shown as nothing (cube slice 3). The second class needs
a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from unittest import mock
import unittest

from tests.cube.test_obligations_and_status import DSN, Followed, ago

from core.cube import status, where  # noqa: E402
from core.occurrences import reading, told  # noqa: E402

ON = {"MINIMOI_OCCURRENCES": "1", "MINIMOI_CUBE_WHERE": "1"}


class OutOfReach(unittest.TestCase):
    def test_a_record_that_cannot_be_reached_is_said_and_never_silence(self):
        def broken():
            raise OSError("no database")
        for reader in ("mc", "cos"):
            got = where.turn(reader, open_record=broken)
            self.assertIn("unknown, not nothing", got.text)
            got.settle(True)                                          # and there is nothing to mark

    def test_off_leaves_the_turn_as_it_was(self):
        with mock.patch.dict("os.environ", {"DATABASE_URL": "x", "MINIMOI_CUBE_WHERE": "0", "MINIMOI_OCCURRENCES": "1"}), \
                mock.patch.object(where, "turn") as turn, mock.patch.object(told, "open_record", side_effect=OSError):
            self.assertIsNone(told.turn("mc"))
            turn.assert_not_called()

    def test_on_both_partners_go_through_it(self):
        with mock.patch.dict("os.environ", {"DATABASE_URL": "x", **ON}), mock.patch.object(where, "turn") as turn:
            for reader in ("mc", "cos"):
                self.assertIs(told.turn(reader), turn.return_value)
        self.assertEqual([c.args[0] for c in turn.call_args_list], ["mc", "cos"])


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Stands(Followed):
    migrations = Followed.migrations + ("core/occurrences/sql/006_read_audit.sql",) * 2

    def setUp(self):
        super().setUp()
        self.sql("TRUNCATE guild.read_audit RESTART IDENTITY")
        for reader in ("mc", "cos"):
            self.sql("INSERT INTO guild.occurrence_readers (reader, from_at) VALUES (%s, %s) ON CONFLICT (reader) DO UPDATE "
                     "SET from_at = EXCLUDED.from_at", reader, ago(600))

    def at(self, reader="mc", **kw):
        return where.where(reader, self.record, **kw)

    def test_startup_reuses_only_the_connection_and_closes_before_settlement(self):
        """P2 startup preserves both partners' evidence and repeats the restore guard per served read."""
        from core import restore
        self.ask("r-open", due=-60)
        self.pass_()
        for reader in ("mc", "cos"):
            now = where.datetime.now(where.timezone.utc)
            baseline = self.at(reader, now=now, owner_words="release approval")
            opened = []

            def connect():
                opened.append(self.connect())
                return opened[-1]

            with mock.patch.object(self.record, "connect", connect), mock.patch.object(told, "refresh"), \
                    mock.patch.object(restore, "require", wraps=restore.require) as guard:
                got = where.turn(reader, open_record=lambda: self.record, now=now, owner_words="release approval")
                self.assertEqual((got.text, got.refs), (baseline.text, baseline.refs))
                self.assertGreaterEqual(guard.call_count, 3)
                self.assertEqual(len(opened), 2)  # readiness and the whole briefing
                self.assertTrue(all(c.closed for c in opened))
                self.assertIs(got._record, self.record)
                got.settle(False)

    def test_startup_discards_failed_connection_without_retrying_the_failed_read(self):
        """A failed part stays unknown. A separate transaction can still serve the next part."""
        from core import restore
        opened = []

        def connect():
            opened.append(self.connect())
            return opened[-1]

        brief = where._Briefing(connect)
        self.addCleanup(brief._release)
        with mock.patch.object(restore, "require", side_effect=[RuntimeError("closed"), None, None]) as guard:
            with self.assertRaises(RuntimeError):
                brief._run(lambda cur: self.fail("served after denial"), serves=True)
            self.assertTrue(opened[0].closed)
            brief._run(lambda cur: cur.execute("SET LOCAL statement_timeout = '123ms'"), serves=True)
            def timeout(cur):
                cur.execute("SHOW statement_timeout")
                return cur.fetchone()["statement_timeout"]
            self.assertNotEqual(brief._run(timeout, serves=True), "123ms")
            self.assertEqual((len(opened), guard.call_count), (2, 3))

    def test_both_partners_get_the_same_answer_with_what_is_late_first(self):
        self.ask("r-open", due=-60)
        late = self.ask("r-late", due=10)
        self.pass_()
        now = where.datetime.now(where.timezone.utc)
        mc, cos = self.at("mc", now=now), self.at("cos", now=now)
        head = lambda w: w.text.split("\n\n")[0]                      # noqa: E731 - what follows names each partner's own tool
        self.assertEqual(head(mc), head(cos))
        self.assertEqual((mc.status, mc.open_total, mc.not_read), ("not_well", 2, []))
        self.assertEqual(mc.open[0]["ask_ref"], late)
        self.assertIn("NOT WELL", mc.text)
        self.assertIn("Waiting for a result: 2, of which overdue: 1.", mc.text)
        self.assertLessEqual(len(head(mc)), where.ROOM)
        self.assertLess(mc.text.index("OVERDUE"), mc.text.index("- open"))

    def test_a_check_that_stopped_is_unknown_and_an_old_list_is_not_repeated(self):
        self.ask("r-1", due=-60)
        got = self.at()
        self.assertEqual((got.status, got.open_total, got.not_read), ("unknown", None, ["what is owed"]))
        self.assertIn("CANNOT SAY", got.text)
        self.pass_()
        self.assertEqual(self.at().open_total, 1)
        later = self.at(now=where.datetime.now(where.timezone.utc) + where.timedelta(minutes=20))
        self.assertEqual((later.status, later.open_total), ("unknown", None))
        self.assertIn("the check that says so has stopped", later.text)

    def test_nothing_owed_is_said_as_nothing(self):
        self.pass_()
        self.assertIn("Nothing asked in the record is waiting", self.at().text)

    def test_one_part_that_fails_is_named_and_the_others_still_answer(self):
        self.ask("r-1", due=-60)
        self.pass_()
        with mock.patch.object(self.record, "waiting", side_effect=OSError):
            got = self.at()
        self.assertEqual((got.not_read, got.open_total, got.since_last), (["what happened"], 1, []))
        self.assertIn("What happened since you last read could not be read", got.text)

    def test_what_a_partner_may_not_see_leaves_no_trace(self):
        self.ask("r-1", due=-60)
        self.pass_()
        for table in ("obligations", "occurrences"):                  # either one closes it
            self.sql(f"UPDATE guild.{table} SET readers = '{{cos}}'")
            self.assertEqual(self.at("mc").open_total, 0, table)
            if table == "occurrences":                                # with the ask itself closed, nothing of it is left
                self.assertEqual(self.at("mc").refs, [])
                self.assertNotIn("ask words", self.at("mc").text)
            self.assertEqual(self.at("cos").open_total, 1)
            self.sql(f"UPDATE guild.{table} SET readers = '{{mc,cos}}'")

    def test_a_failure_a_partner_may_not_see_is_not_counted_named_or_turned_into_well(self):
        self.healthy()
        self.ask("r-hidden", due=10)
        self.sql("UPDATE guild.occurrences SET readers = '{cos}' WHERE source = 'exchange'")
        self.record.ingest("guard", "w-1:3", "held", "guard result", relations={"state": "held"}, readers=("cos",))
        self.record.ingest("job", "dev:backup-s3", "x", "job health", happened_at=ago(1), relations={"needs_action": True}, readers=("cos",))
        self.pass_()
        mc, cos = self.at("mc"), self.at("cos")
        self.assertEqual((mc.status, cos.status, mc.open_total, cos.open_total), ("unknown", "not_well", 0, 1))
        for said in (mc.text.split("\n\n")[0], str(mc.reasons)):
            for hidden in ("1 asks", "past their review", "work threads", "backup-s3", "NOT WELL"):
                self.assertNotIn(hidden, said)
        self.assertEqual(mc.reasons.count("verifier: " + status.NOT_SHOWN), 1)
        for named in ("1 asks are past", "work threads", "backup-s3"):
            self.assertIn(named, str(cos.reasons))
        self.ask("r-seen", due=10)                                     # one of two: only the one MC may see is counted
        self.pass_()
        mc = self.at("mc")
        self.assertEqual((mc.status, mc.open_total), ("not_well", 1))
        self.assertIn("1 asks are past", str(mc.reasons))
        self.assertIn("2 asks are past", str(self.at("cos").reasons))

    def test_the_comparison_and_the_status_are_each_dated_on_their_own(self):
        self.ask("r-1", due=-60)
        for table, column in (("verifier_runs", "finished_at"), ("status_passes", "as_of")):
            for shift in ("- interval '20 minutes'", "+ interval '20 minutes'"):
                self.sql("TRUNCATE guild.verifier_runs, guild.status_passes")
                self.pass_()
                self.sql(f"UPDATE guild.{table} SET {column} = {column} {shift}")
                got = self.at()
                self.assertEqual(got.status, "unknown", (table, shift))
                self.assertEqual(got.open_total, None if table == "verifier_runs" else 1, (table, shift))
                self.assertIn("in the last 15 minutes" if table == "verifier_runs" else "the check that says so", str(got.reasons))

    def test_a_status_kept_without_its_inputs_vouches_for_nothing(self):
        self.pass_()
        for doc in ('{"reasons": []}', '{"inputs": {"a": 1}}', '{"inputs": []}'):
            self.sql("UPDATE guild.status_passes SET well = true, doc = %s", doc)
            self.assertEqual((self.at().status, self.at().reasons), ("unknown", [status.NOT_SHOWN]), doc)

    def test_only_an_answered_turn_moves_the_place_and_a_preview_never(self):
        no = self.ask("r-1", due=-60)
        self.pass_()
        handed = lambda: self.sql("SELECT reader, no FROM guild.occurrence_handed")  # noqa: E731
        self.at(preview=True).settle(True)
        self.at().settle(False)
        self.assertEqual(handed(), [])
        self.at().settle(True)
        self.assertEqual(handed(), [("mc", no)])
        self.assertEqual((self.at("mc").since_last, self.at("cos").since_last), ([], [f"o-{no}"]))
        self.assertEqual(self.at("mc").open_total, 1)                 # read is not done: it is still owed

    def test_the_whole_list_is_one_reference_away(self):
        for n in range(25):
            self.ask(f"r-{n}", minutes_ago=60 + n, due=-60 - n)
        self.pass_()
        text = self.at().text
        self.assertIn("more: open o-open for the list.)", text)
        lines, facts = reading.listed(self.record, "mc", reading.parse("o-open")[1])
        self.assertEqual((facts["open"], len(facts["listed"])), (25, 20))
        self.assertIn("with start 21.", lines[-1])
        self.assertIn("with offset 21.", reading.listed(self.record, "cos", "open")[0][-1])
        rest = reading.listed(self.record, "mc", "open", 21)[1]["listed"]
        self.assertEqual(len(set(facts["listed"]) | set(rest)), 25)

    def test_both_partners_own_tools_page_the_list_and_say_the_real_total(self):
        from core import occurrences
        from core.mc_tools import agent_notes_read
        from domains.cos import tool_listener
        for n in range(25):
            self.ask(f"r-{n}", minutes_ago=60 + n, due=-60 - n)
        with mock.patch.object(occurrences, "enabled", return_value=True), \
                mock.patch.object(occurrences, "record", return_value=self.record):
            self.assertIsNone(agent_notes_read.occurrence("o-open")[1]["total"])   # not checked yet: unknown, not one
            self.pass_()
            seen = {"mc": [], "cos": []}
            for at in (1, 21):
                facts = agent_notes_read.occurrence("o-open", start=at)[1]
                self.assertEqual(facts["total"], 25)
                seen["mc"] += facts["listed"]
                answer = tool_listener._occurrence((None, "open"), at)
                seen["cos"] += (answer.get_json() if hasattr(answer, "get_json") else answer)["data"]["listed"]
        self.assertEqual(seen["mc"], seen["cos"])
        self.assertEqual(len(set(seen["mc"])), 25)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.occurrence_handed"), [(0,)])   # looking marks nothing

    def test_every_list_form_answers_beside_the_others_and_only_unshown_moves_a_place(self):
        first = self.ask("r-0", due=-60)
        for n in range(1, 25):
            self.ask(f"r-{n}", minutes_ago=60 + n, due=-60 - n)
        self.pass_()
        handed = lambda: self.sql("SELECT count(*) FROM guild.occurrence_handed WHERE reader = 'mc'")[0][0]  # noqa: E731

        def read(ref, start=0):
            number, which = reading.parse(ref)
            return (reading.listed(self.record, "mc", which, max(start, 1)) if which else
                    reading.one(self.record, "mc", number, start))[1]
        for ref in ("o-open", "o-recent", "o-find:words", "o-pending", f"o-follow:{first}"):
            self.assertTrue(read(ref)["listed"], ref)
            self.assertEqual(handed(), 0, ref)
        reading.listed(self.record, "mc", "unshown", preview=True)
        self.assertEqual(handed(), 0)
        self.assertEqual((read("o-unshown")["waiting"], handed()), (25, 20))
        self.assertEqual((read("o-unshown")["waiting"], handed()), (5, 25))        # the rest, by asking again
        self.assertEqual(read("o-open")["open"], 25)                               # shown is not done
        self.assertEqual(self.sql("SELECT count(*) FROM guild.read_audit"), [(0,)])

    def test_every_opening_is_on_record_and_denied_looks_like_absent(self):
        no = self.ask("r-1")
        reading.one(self.record, "mc", no)
        self.sql("UPDATE guild.occurrences SET readers = '{cos}'")
        said = []
        for number in (no, 9999):
            with self.assertRaises(LookupError) as caught:
                reading.one(self.record, "mc", number)
            said.append(str(caught.exception))
        self.assertEqual(said[0], said[1])
        self.assertEqual(self.sql("SELECT reader, ref, page, outcome FROM guild.read_audit ORDER BY id"),
                         [("mc", f"o-{no}", 1, "served"), ("mc", f"o-{no}", 1, "denied"), ("mc", "o-9999", 1, "absent")])


for _name in [n for n in vars(Followed) if n.startswith("test_")]:    # the fixture is shared; its tests run in their own file
    if _name not in vars(Stands):
        setattr(Stands, _name, None)
del Followed

if __name__ == "__main__":
    unittest.main()
