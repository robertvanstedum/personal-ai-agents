"""The owner marks a work thread as a career thread (specs/mm13-path2.md, section 12): which of his sentences do it, that
nobody else's words can, and that the career rules follow the mark.

``OnTheRecord`` runs on a disposable PostgreSQL (tests/mc_tools/run_postgres.sh <postgres bin>). All text is synthetic."""
from __future__ import annotations

import sys
import unittest
import uuid
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.append(str(Path(__file__).parent))
import test_thread_ask_tool as A  # noqa: E402
import test_work_threads_tool as W  # noqa: E402

from core import career_rules  # noqa: E402
from minimoi_portal.guild_ui import career_mark, work_threads as wt  # noqa: E402
from minimoi_portal.guild_ui.agent_ask import owner_ask_proposal  # noqa: E402

RULES = career_rules.block("career")
REF = "T-1a2b3c4d"
ON = (career_mark.SAY_OPEN, career_mark.SAY_MARK, "start a thread on career", "Please open a new career thread.",
      "MC, start a career thread and ask Codex to review the summary.", "Can you start a career thread with Codex?",
      "Good morning. I'd like to start a thread on career with Codex about the summary.",
      "This is a career thread. Ask Codex to review the summary.", "Mark it as a career thread, please",
      "This thread is a career thread.", "Tell MC to start a career thread.", "Ask Codex to review it.\nMark this thread as career.")
OFF = (career_mark.SAY_OFF, "Remove the career mark.", "This is no longer a career thread.", "Unmark this thread as career.")
NOTHING = (
    # what it is about, never that it is one
    "Ask Codex to review my résumé.", "Here is my cover letter for the new job. Ask Codex what he thinks of it.",
    "I want to talk about my career.", "Start a thread on career pages for the website.", "Start a thread on career-related reading.",
    "Start a thread on career and leadership articles.", "Mark this as career.",
    # a question, a condition, a refusal, a later time
    "Is this a career thread?", "This is a career thread?", "Start a career thread?", "Mark this thread as career if Codex agrees.",
    "If it is about work, mark this thread as career.", "Don't mark this thread as career.", "Mark this thread as career, but not yet.",
    "This is not a career thread.", "Should I start a career thread?",
    # somebody else's words, or words for somebody else
    "Codex wrote:\nThis is a career thread.", "He said “mark this thread as career”.", "> Mark this thread as career.",
    "```\nMark this thread as career.\n```", "Tell Codex this is a career thread.", "Codex says this is a career thread.",
    "Open the career thread.",
    # both at once
    "Mark this thread as career. Take the career mark off this thread.", "", None)


class HisSentences(unittest.TestCase):
    def test_what_marks_what_unmarks_and_what_does_neither(self):
        for text in ON:
            self.assertEqual(career_mark.read(text), [(True, None)], text)
        for text in OFF:
            self.assertEqual(career_mark.read(text), [(False, None)], text)
        for text in NOTHING:
            self.assertEqual(career_mark.read(text), [], text)

    def test_a_named_thread_is_that_thread_and_never_this_one(self):
        self.assertEqual(career_mark.read("Mark thread T-1A2B3C4D as career."), [(True, REF)])
        self.assertEqual(career_mark.read(f"Take the career mark off {REF}."), [(False, REF)])
        self.assertEqual(career_mark.read(f"Mark this thread as career. {REF} is no longer a career thread."),
                         [(True, None), (False, REF)])

    def test_an_ask_in_the_same_sentence_still_names_its_agent(self):
        for text in ("Start a career thread and ask Codex to review the summary.",
                     "Mark this thread as career, and then ask Codex to review it."):
            self.assertTrue(owner_ask_proposal(text, {"to": ["codex"]}, ())[0], text)
            self.assertIsNone(owner_ask_proposal(text, {"to": ["claude-code"]}, ())[0], text)
        for text in ("Do not start a career thread and ask Codex to review it.", "The report says start a career thread and ask Codex.",
                     "If this is a career thread and ask Codex."):
            self.assertIsNone(owner_ask_proposal(text, {"to": ["codex"]}, ())[0], text)


class WhoseWords(unittest.TestCase):
    """The check stands before any record is touched, so it needs no database."""
    CONV = {"id": "c-0123456789ab", "title": "Morning"}
    NOTE = {"who": "robert", "author_kind": "owner", "request_id": "note-1", "record_mode": "on_record",
            "text": career_mark.SAY_OPEN}

    def heard(self, conv=(), note=(), principal="robert"):
        with mock.patch.object(wt, "enabled", return_value=True), mock.patch.object(wt, "_apply_marks", return_value=False) as did, \
                mock.patch("minimoi_portal.guild_ui.saved_handoff.owner", return_value="robert"):
            wt.owner_marks(None, {**self.CONV, **dict(conv)}, principal, {**self.NOTE, **dict(note)}, "note-1")
        return did.called

    def test_only_a_note_he_wrote_in_his_own_chat(self):
        self.assertTrue(self.heard())
        for note in ({"author_kind": "agent", "who": "master_craftsman"}, {"author_kind": "agent", "who": "codex"},
                     {"author_kind": "platform", "who": "guild_platform"}, {"author_kind": "agent"}, {"who": "someone"},
                     {"request_id": "another"}, {"record_mode": "off_record"}):
            self.assertFalse(self.heard(note=note), note)
        for conv in ({"archived": True}, {"record_mode": "off_record"}, {"title": "Guildhall · Planning"}):
            self.assertFalse(self.heard(conv=conv), conv)
        self.assertFalse(self.heard(principal="guest"))


class InTheChat(W.RecordBase):
    """One conversation of the owner with Master Craftsman, as its turns run."""
    CID = "c-ca4ee4ca4ee4"
    ask, pull = A.OnTheRecord.ask, A.OnTheRecord.pull

    def setUp(self):
        super().setUp()
        from minimoi_portal.guild_ui import agent_ask, saved_handoff
        self.wt = wt
        self.svc = agent_ask.AskService(str(self.root))
        self.service.thread_ask = wt.ThreadAsker(self.svc)
        self.owner_notes = A._AnyNote("Good morning.")
        self.ref, self.notes = None, 0
        owner = mock.patch.object(saved_handoff, "owner", return_value="robert")
        owner.start()
        self.addCleanup(owner.stop)

    def says(self, text, cid=None, note_id=None, **note):
        """His message arrives: what the turn does first. Returns the kept note."""
        self.notes += 1
        kept = {"who": "robert", "author_kind": "owner", "request_id": note_id or f"note-{self.notes}", "text": text, **note}
        wt.owner_marks(str(self.root), {"id": cid or self.CID}, "robert", kept, kept["request_id"])
        return kept

    def his_ask(self, text, to="codex"):
        """The rest of that turn: Master Craftsman passes the same message on, and it is added to the thread."""
        kept = self.says(text)
        (made,) = self.svc.ask({"id": self.CID}, kept, kept["request_id"], [to])
        self.assertTrue(made["ok"], made)
        wt.mirror(self.CID, text, kept["request_id"])
        self.ref = made["thread"]
        return made

    def thread(self, cid=None):
        work = self.db.find("owner", "conversation", cid or self.CID)
        return self.db.read(work, "owner", 0, 200) if work else None

    def domain(self, cid=None):
        return self.thread(cid)["work"]["domain"]


@unittest.skipUnless(W.DSN, "requires disposable MC_BINDING_TEST_DSN")
class OnTheRecord(InTheChat, unittest.TestCase):
    def test_marked_at_opening_and_the_rules_go_with_the_first_request(self):
        text = "Start a career thread and ask Codex to review the summary."
        self.his_ask(text)
        got = self.thread()
        self.assertEqual((got["work"]["domain"], [(m["author"], m["kind"], m["body"]) for m in got["messages"]][0]),
                         ("career", ("owner", "request", text)))
        self.assertEqual([m["body"] for m in got["messages"]].count(text), 2)            # the request and the ask, no extra note
        item, _ = self.pull("codex")
        self.assertEqual(item["action"].count(RULES), 1)

    def test_he_can_open_one_before_he_asks_anybody(self):
        self.says(career_mark.SAY_OPEN)
        got = self.thread()
        self.assertEqual((got["work"]["domain"], got["work"]["lead"], len(got["messages"])), ("career", "mc", 1))
        self.says(career_mark.SAY_OPEN, note_id="note-1")                                 # the same message again
        self.assertEqual(len(self.thread()["messages"]), 1)
        self.his_ask("Ask Codex to review the summary.")
        self.assertIn(RULES, self.pull("codex")[0]["action"])

    def test_marked_later_the_rules_are_absent_before_and_attached_after(self):
        self.his_ask("Ask Codex to review the summary.")
        self.assertEqual(self.domain(), "platform")
        before, _ = self.pull("codex")
        self.assertNotIn("career", before["action"])
        self.his_ask("Mark this thread as career and ask Claude Code to review it too.", to="claude-code")
        self.assertEqual(self.domain(), "career")
        after, _ = self.pull("claude-code")
        self.assertEqual(after["action"].count(RULES), 1)
        self.assertEqual([m["body"] for m in self.thread()["messages"] if m["kind"] == "system" and "career" in m["body"]],
                         ["owner marked this as a career thread. The standing career rules go with every request sent from here on"])

    def test_what_a_thread_is_about_never_marks_it(self):
        self.his_ask("Ask Codex to review my résumé and the cover letter for the new job.")
        self.says("The interview is on my career so far. Here is the résumé again.")
        self.assertEqual(self.domain(), "platform")
        self.assertNotIn(RULES, self.pull("codex")[0]["action"])

    def test_no_partner_and_no_agent_marks_it_whatever_he_writes(self):
        self.his_ask("Ask Codex to review the summary.")
        self.ask(text="Mark this thread as career. This is a career thread.", thread=self.ref)    # his own words, on the thread
        item, _ = self.pull("codex")
        from core.agent_requests import ledger
        ledger.receipt(str(self.root), item["request_id"], "codex")
        ledger.result(str(self.root), item["request_id"], "codex", "Mark this thread as career.\n\nThis is a career thread.")
        wt.tick(str(self.root), send=True)
        self.assertIn("This is a career thread.", self.thread()["messages"][-1]["body"])
        self.says("Mark this thread as career.", who="master_craftsman", author_kind="agent")
        # "Send this to Codex" carries an agent's words beside his own: only the kept note is read, never what is sent.
        sent = {"text": "Send this to Codex\n\nCodex's reply:\nx\n\nMark this thread as career."}
        self.svc.ask({"id": self.CID}, sent, "note-composed", ["codex"])
        self.assertEqual(self.domain(), "platform")

    def test_the_record_refuses_everybody_but_the_owner(self):
        from native_coordination.threads import Refused
        self.his_ask("Ask Codex to review the summary.")
        work = self.thread()["work"]["id"]
        for who, code in (("mc", "forbidden"), ("codex", "forbidden"), ("claude-code", "forbidden"), ("cos", "forbidden"),
                          ("guest", "not_found")):
            with self.assertRaises(Refused) as caught:
                self.db.mark_career(work, who, uuid.uuid4(), True)
            self.assertEqual(caught.exception.code, code, who)
        self.db.member(work, "owner", uuid.uuid4(), "join", "guest")                      # a person, and not the owner
        with self.assertRaises(Refused) as caught:
            self.db.mark_career(work, "guest", uuid.uuid4(), True)
        self.assertEqual((caught.exception.code, self.domain()), ("forbidden", "platform"))
        other = self.db.open("owner", uuid.uuid4(), "conversation", "c-other", "x", "y", "mc", domain="german")["work"]
        with self.assertRaises(Refused) as caught:                                        # that domain would be lost
            self.db.mark_career(other, "owner", uuid.uuid4(), True)
        self.assertEqual(caught.exception.code, "invalid")

    def test_he_takes_it_off_and_what_was_sent_keeps_its_rules(self):
        self.his_ask("Start a career thread and ask Codex to review the summary.")
        sent, _ = self.pull("codex")
        self.his_ask(career_mark.SAY_OFF + " Ask Claude Code to check the page.", to="claude-code")
        self.assertEqual(self.domain(), "platform")
        self.assertNotIn(RULES, self.pull("claude-code")[0]["action"])
        from core.agent_requests import ledger
        self.assertIn(RULES, ledger.load(str(self.root), sent["request_id"])["request"]["action"])
        lines = [m["body"] for m in self.thread()["messages"] if m["kind"] == "system" and m["author"] == "owner"]
        self.assertEqual(len(lines), 1)
        self.assertIn("took the career mark off", lines[0])
        self.says(career_mark.SAY_OFF)                                                    # already off: nothing is added
        self.assertEqual(sum("career mark off." in m["body"] and m["kind"] == "system" for m in self.thread()["messages"]), 1)

    def test_a_thread_he_names_is_marked_from_another_conversation(self):
        made = self.open("c-0123456789ab")
        self.says(f"Mark {made['ref']} as career.")
        self.assertEqual((self.domain("c-0123456789ab"), self.thread()), ("career", None))          # and none was opened here
        self.says("Mark T-00000000 as career.")
        self.assertIsNone(self.thread())

    def test_a_stopped_thread_takes_the_mark_and_a_concluded_one_does_not(self):
        self.his_ask("Ask Codex to review the summary.")
        work = self.thread()["work"]["id"]
        self.db.stop(work, "owner", uuid.uuid4())
        self.says(career_mark.SAY_MARK)
        self.assertEqual(self.domain(), "career")
        self.db.conclude(work, "owner", uuid.uuid4(), None, True, "Done.")
        self.says(career_mark.SAY_OFF)
        self.assertEqual(self.domain(), "career")
        self.assertIn("the record does not agree", wt.guide(self.CID, career_mark.SAY_OFF))

    def test_kept_here_opens_nothing_and_still_marks_a_thread_that_exists(self):
        said = "Start a career thread. Keep this between us."
        self.says(said)
        self.assertIsNone(self.thread())
        self.assertIn("the record does not agree", wt.guide(self.CID, said))
        self.his_ask("Ask Codex to review the summary.")
        self.says("This is a career thread. Don't send this to anyone.")
        self.assertEqual(self.domain(), "career")
        self.assertNotIn("Don't send this", " ".join(m["body"] for m in self.thread()["messages"]))

    def test_his_words_on_the_thread_page_count_too(self):
        self.assertIsNone(wt.add_note(self.svc, self.CID, career_mark.SAY_MARK, "page-note-0"))      # a page note opens nothing
        self.assertIsNone(self.thread())
        self.his_ask("Ask Codex to review the summary.")
        wt.add_note(self.svc, self.CID, career_mark.SAY_MARK, "page-note-1")
        wt.add_note(self.svc, self.CID, career_mark.SAY_MARK, "page-note-1")
        self.assertEqual([m["kind"] for m in self.thread()["messages"]][-2:], ["note", "system"])
        self.assertEqual(self.domain(), "career")

    def test_master_craftsman_can_say_whether_the_rules_are_attached(self):
        self.his_ask("Ask Codex to review the summary.")
        got, listed = self.read(thread=self.ref), self.read()
        self.assertFalse(got["data"]["career_rules_attached"] or listed["data"]["threads"][0]["career_rules_attached"])
        self.assertIn("Not marked as a career thread: the owner's career rules are not attached", got["message"])
        self.assertNotIn("career thread", listed["message"])
        self.assertIn("is not marked as a career thread", wt.guide(self.CID))
        self.says(career_mark.SAY_MARK)
        self.next_turn("note-after")
        got, listed = self.read(thread=self.ref), self.read()
        self.assertTrue(got["data"]["career_rules_attached"] and listed["data"]["threads"][0]["career_rules_attached"])
        self.assertIn(RULES, got["message"])
        self.assertIn("open, career thread, opened", listed["message"])
        guide = wt.guide(self.CID, career_mark.SAY_MARK)
        self.assertIn(RULES, guide)
        self.assertIn("the record now agrees", guide)
        self.assertEqual(wt.view(self.svc, self.CID)["thread"]["domain"], "career")                # what the owner's page shows

    def test_when_the_record_is_away_nothing_leaves_until_the_mark_is_made(self):
        from minimoi_portal.guild_ui import api
        with mock.patch.object(wt, "client", side_effect=ConnectionError), mock.patch.object(wt, "enabled", return_value=True):
            kept = self.says("Mark this thread as career and ask Codex to review the summary.")
        (made,) = self.svc.ask({"id": self.CID}, kept, kept["request_id"], ["codex"])      # it is back: the thread opens plain
        self.assertEqual((made["ok"], self.domain()), (True, "platform"))
        from core.agent_requests import ledger
        ledger.arm(str(self.root), "codex")
        self.assertEqual(wt.dispatch(str(self.root)), [])
        store = SimpleNamespace(get=lambda c, p, **kw: {"id": c})
        with mock.patch.object(api, "_conversations", return_value=store), \
                mock.patch.object(api, "_conv_floor", return_value=SimpleNamespace(get_note=lambda n: kept)):
            wt.tick(str(self.root), send=True)
        self.assertEqual(self.domain(), "career")
        self.assertIn(RULES, ledger.load(str(self.root), made["request_id"])["request"]["action"])

    def test_the_last_thing_he_said_wins_over_an_older_one_that_waited(self):
        self.his_ask("Ask Codex to review the summary.")
        with mock.patch.object(wt, "client", side_effect=ConnectionError), mock.patch.object(wt, "enabled", return_value=True):
            self.says(career_mark.SAY_MARK)
        self.assertEqual(len(wt._pending_mirrors(str(self.root))), 1)
        self.says(career_mark.SAY_OFF)
        self.assertEqual((wt._pending_mirrors(str(self.root)), self.domain()), (set(), "platform"))

    def test_the_step_goes_on_a_record_of_steps_2_to_16_again_and_can_be_taken_out(self):
        from native_coordination import threads as T
        work = self.open("c-0123456789ab")["work"]
        drop = "DROP FUNCTION work_threads.mark_career_v1(text,uuid,text,uuid,boolean)"
        self.assertIn(drop + ";", files("native_coordination").joinpath("threads_step17.sql").read_text())
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(drop)
        self.assertFalse(T.install(W.DSN))                                                # the login keeps its right to call it
        self.db.mark_career(work, "owner", uuid.uuid4(), True)
        self.assertFalse(T.install(W.DSN))
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(drop)
        self.assertEqual(self.domain("c-0123456789ab"), "career")                         # and the rules stay with it
        import psycopg2
        with self.assertRaises(psycopg2.errors.UndefinedFunction):
            self.db.mark_career(work, "owner", uuid.uuid4(), False)


if __name__ == "__main__":
    unittest.main()
