"""Each partner turn leaves one row, and no second copy of what was said (cube slice 4). The second class needs a disposable
PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from types import SimpleNamespace
from unittest import mock
import unittest

from tests.cube.test_obligations_and_status import DSN, NOW, PostgresFixture, ago

from core.cube import turns
from core.occurrences import told
from core.occurrences.store import Occurrences

CHAT = {"id": "c", "principal": "owner"}
SAVED = {"conversation_id": "cosc-1", "private": False}
# not saved, not readable, or a chat of which nothing may be kept: for either partner
NOT_KEPT = (None, {}, [], {"id": ""}, {**CHAT, "uat": True}, {**CHAT, "unfiled": True}, {**CHAT, "private": True},
            {**CHAT, "record_mode": "off_record"}, {**CHAT, "record_mode": "?"}, {**CHAT, "off_record": True}, {**SAVED, "uat": True},
            {**SAVED, "private": True}, {**SAVED, "read_only": True}, {"conversation_id": "cosc-1"}, {"private": False})
ON = {"MINIMOI_OCCURRENCES": "1", "MINIMOI_CUBE_TURNS": "1", "DATABASE_URL": "x"}


def a_told(record=object(), reader="mc", text="the block", shown=(7, 9)):
    return told.Told(record, reader, text, list(shown))


class Hooks(unittest.TestCase):
    def test_the_records_block_is_found_inside_either_partners_state(self):
        from domains.cos.catch_up import Told as CosTold
        from minimoi_portal.guild_ui.api import _WithHappened
        import inspect
        takes_shared = "shared" in inspect.signature(_WithHappened).parameters   # the staging line's wrapper says so

        def wrap(state, happened, shared=True):
            return _WithHappened(state, happened, **({"shared": shared} if takes_shared else {}))
        block, agents = a_told(), SimpleNamespace(text="agents", mark=lambda: None)
        other = told.Told(None, "mc", "initiative evidence", [])                # the staging line nests one with no record
        cos = CosTold("x", lambda arrived: None)
        self.assertIsNone(turns.told_in(cos))
        cos.happened = block
        for state in (block, wrap(agents, block), wrap(wrap(agents, block), other, shared=False), cos):
            self.assertIs(turns.told_in(state), block)
        if takes_shared:
            self.assertIsNone(turns.told_in(wrap(agents, block, shared=False)))      # a test chat leaves no row
        self.assertIsNone(turns.told_in(None))
        self.assertIsNone(turns.told_in(agents))

    def test_off_writes_nothing_and_a_broken_record_never_reaches_the_turn(self):
        turn = dict(turn_id="t", chat=lambda: CHAT, started_at=NOW, outcome="answered")
        with mock.patch.dict("os.environ", ON):
            self.assertIsNone(turns.keep(a_told(), environ={**ON, "MINIMOI_CUBE_TURNS": "0"}, **turn))
            with self.assertLogs("cube.turns", "WARNING"):
                turns.keep(a_told(), **turn).join(5)                            # object() has no _run

    def test_master_craftsman_keeps_no_test_unfiled_or_off_record_chat_and_reads_the_chat_again(self):
        from minimoi_portal.guild_ui import api
        store = mock.Mock()
        with mock.patch.object(turns, "keep") as keep:
            for conv in NOT_KEPT:
                api._keep_turn(store, a_told(), conv, "t", NOW, None, None, "answered", "hi")
            keep.assert_not_called()
            api._keep_turn(store, a_told(), CHAT, "t", NOW, {"provider": "p", "model": "m"}, None, "answered", "hi")
        self.assertEqual((keep.call_args.kwargs["model_requested"], keep.call_args.kwargs["model_served"]), ("p/m", None))
        self.assertIs(keep.call_args.kwargs["chat"](), store.get.return_value)
        store.get.assert_called_once_with("c", "owner")

    def test_chief_of_staff_keeps_nothing_without_a_saved_chat(self):
        with mock.patch.dict("os.environ", ON):
            from domains.cos import chief_of_staff as cos
        binding = {"history": {"conversation_id": "cosc-1"}}
        with mock.patch.dict("os.environ", ON), mock.patch.object(turns, "keep") as keep, mock.patch.object(cos, "_history") as history:
            for none in (None, {}, {"origin": "owner"}, {"history": None}, {"history": {}}, {"history": {"conversation_id": ""}}):
                cos._keep_turn(a_told(), none, NOW, turn_id="t")
            keep.assert_not_called()
            cos._keep_turn(a_told(), binding, NOW, turn_id="t")
            self.assertIs(keep.call_args.kwargs["chat"](), history.conversation.return_value)
            history.conversation.assert_called_once_with("cosc-1")
        self.assertEqual(keep.call_args.kwargs["outcome"], "failed")

    def test_chief_of_staff_keeps_an_answered_and_a_failed_turn_through_her_own_entry(self):
        with mock.patch.dict("os.environ", ON):
            from domains.cos import chief_of_staff as cos
        block = a_told(reader="cos")
        done = SimpleNamespace(turn_id="t-9", output_limit_reached=False, configured_primary="p/a", served_provider="p", model_label="b",
                               reply="hi")

        class Service:
            def __init__(self, **given):
                self.given = given

            def handle(self, request):
                self.given["catch_up"]({})
                if request.text == "fail":
                    raise OSError("the model did not answer")
                return done
        with mock.patch.dict("os.environ", ON), mock.patch.object(cos, "ConferTurnService", Service), \
                mock.patch.object(cos, "_catch_up_for", return_value=block), mock.patch.object(turns, "keep") as keep, mock.patch.object(cos, "_history"):
            chat = {"origin": "owner", "history": {"conversation_id": "cosc-1"}}
            self.assertIs(cos._process_confer_turn("hello", turn_id="t-9", binding=chat), done)
            with self.assertRaises(OSError):
                cos._process_confer_turn("fail", turn_id="t-10", binding=chat)
            done.served_provider = None                                          # no receipt: the label is only a setting
            cos._process_confer_turn("hello", turn_id="t-9", binding=chat)
            cos._process_confer_turn("hello", turn_id="t-11")                    # no saved chat: nothing is kept
        self.assertIsNone(keep.call_args_list.pop().kwargs["model_served"])
        self.assertEqual([(c.args[0] is block, c.kwargs["turn_id"], c.kwargs["outcome"], c.kwargs["model_served"], c.kwargs["reply"])
                          for c in keep.call_args_list], [(True, "t-9", "answered", "p/b", "hi"), (True, "t-10", "failed", None, None)])


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Kept(PostgresFixture, unittest.TestCase):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/occurrences/sql/001_occurrences.sql",
                  "core/occurrences/sql/007_turn_records.sql", "core/occurrences/sql/007_turn_records.sql")

    def setUp(self):
        self.sql("TRUNCATE guild.turn_records CASCADE")
        self.record = Occurrences(self.connect)

    def sql(self, text, *args):
        with self.guard.cursor() as cur:
            cur.execute(text, args or None)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def write(self, turn_id="t-1", reader="mc", **kw):
        return turns.write(self.record, **{**dict(reader=reader, turn_id=turn_id, chat=CHAT, started_at=ago(1), outcome="answered",
                                                  told=a_told(self.record, reader), reply="PRIVATE REPLY"), **kw})

    def test_one_row_that_says_what_is_known_and_never_the_reply(self):
        self.assertTrue(self.write(model_requested="p/m"))
        self.assertFalse(self.write(reply="other"))                             # the same turn again changes nothing
        self.assertTrue(self.write(reader="cos"))
        self.assertEqual(self.sql("SELECT model_requested, model_served, handed_refs, reply_chars FROM guild.turn_records WHERE reader = 'mc'"),
                         [("p/m", None, ["o-7", "o-9"], 13)])
        self.assertEqual(self.sql("SELECT text FROM guild.turn_handed WHERE reader = 'mc'"), [("the block",)])
        everything = str(self.sql("SELECT r::text, h::text FROM guild.turn_records r JOIN guild.turn_handed h USING (reader, turn_id)"))
        self.assertNotIn("PRIVATE", everything)

    @mock.patch.dict("os.environ", ON)
    def test_a_chat_of_which_nothing_may_be_kept_leaves_no_row_whoever_calls(self):
        def gone():
            raise LookupError("the chat was deleted during the turn")
        turn = dict(turn_id="t", started_at=NOW, outcome="answered")
        for reader in ("mc", "cos"):
            for chat in NOT_KEPT:
                self.assertFalse(self.write(reader=reader, chat=chat), chat)
                turns.keep(a_told(self.record, reader), chat=lambda: chat, **turn).join(5)   # noqa: B023 - joined at once
            with self.assertLogs("cube.turns", "WARNING"):
                turns.keep(a_told(self.record, reader), chat=gone, **turn).join(5)
        self.assertEqual(self.sql("SELECT (SELECT count(*) FROM guild.turn_records), (SELECT count(*) FROM guild.turn_handed)"), [(0, 0)])
        turns.keep(a_told(self.record), chat=lambda: CHAT, **turn).join(5)
        turns.keep(a_told(self.record, "cos"), chat=lambda: SAVED, **turn).join(5)
        self.assertEqual(self.sql("SELECT reader, conversation FROM guild.turn_records ORDER BY 1"), [("cos", "cosc-1"), ("mc", "c")])

    def test_a_turn_without_a_reply_is_kept_as_what_it_was(self):
        for n, outcome in enumerate(("cut_off", "stopped", "failed")):
            self.write(f"t-{n}", outcome=outcome, reply=None)
        self.assertEqual(self.sql("SELECT DISTINCT reply_sha256, reply_chars FROM guild.turn_records"), [(None, None)])

    def test_a_credential_in_the_block_is_not_kept(self):
        self.write(told=a_told(self.record, text="password: hunter2hunter2"))
        self.assertNotIn("hunter2", str(self.sql("SELECT text FROM guild.turn_handed")))

    def test_detail_goes_after_30_days_and_says_so_and_the_row_after_12_months(self):
        for turn_id, age in (("old", "31 days"), ("ancient", "13 months"), ("near", "29 days")):
            self.write(turn_id)
            self.sql("UPDATE guild.turn_records SET finished_at = clock_timestamp() - %s::interval WHERE turn_id = %s", age, turn_id)
        self.write("now")
        self.assertEqual(self.sql("SELECT turn_id, detail_expired_at IS NOT NULL FROM guild.turn_records ORDER BY 1"),
                         [("near", False), ("now", False), ("old", True)])
        self.assertEqual(self.sql("SELECT turn_id FROM guild.turn_handed ORDER BY 1"), [("near",), ("now",)])


if __name__ == "__main__":
    unittest.main()
