"""What the owner types while an ask is open, and what Master Craftsman is told about where an ask stands
(specs/mm13-path2.md, section 14).

Runs on a disposable PostgreSQL (tests/mc_tools/run_postgres.sh <postgres bin>). All text is synthetic."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.append(str(Path(__file__).parent))
import test_chat_ask_is_sent as S  # noqa: E402
import test_work_threads_tool as W  # noqa: E402

from core.agent_requests import ledger  # noqa: E402
from minimoi_portal.guild_ui import work_delegation, work_threads as wt  # noqa: E402

LATE = "typed after Claude Code had read the thread"


@unittest.skipUnless(W.DSN, "requires disposable MC_BINDING_TEST_DSN")
class WhileAnAskIsOpen(S.InTheChatSent, unittest.TestCase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"MINIMOI_ENV": "staging", "MINIMOI_THREAD_RECHECK": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.since(S.stamp(days=1))
        self.his_ask("Ask Claude Code to add up 2 and 3.", to="claude-code")
        self.passes()
        (self.first,) = self.requests()

    def types(self, text):
        """A message in the chat that Master Craftsman answers himself."""
        kept = self.says(text)
        wt.mirror(self.CID, text, kept["request_id"])

    def bodies(self, kind):
        return [m["body"] for m in self.thread()["messages"] if m["kind"] == kind]

    def test_a_status_question_is_no_second_request_and_leaves_the_answer_as_it_is(self):
        self.types("Did Claude Code get it?")
        self.answered(self.first)
        self.passes(3)
        self.assertEqual((len(self.requests()), len(self.bodies("ask")), self.bodies("answer")), (1, 1, ["5"]))
        self.assertEqual(self.db.pending("mc"), [])

    def test_the_record_says_which_words_the_answer_does_not_take_in(self):
        self.types("Did Claude Code get it?")
        wt.add_note(self.svc, self.CID, "It is for the garden club.", "page-1")
        self.answered(self.first)
        self.passes(3)
        (said,) = [b for b in self.bodies("note") if LATE in b]
        self.assertIn("messages 4, 5 of the owner", said)
        self.assertEqual(len(self.requests()), 1)
        self.assertIn(LATE, self.read(thread=self.ref)["message"])

    def test_words_the_agent_read_or_that_went_as_their_own_ask_are_not_named(self):
        self.answered(self.first)
        self.passes()
        self.types("The list is final.")
        self.his_ask("Ask Claude Code to add up 4 and 5.", to="claude-code")
        self.passes()
        self.his_ask("Ask Codex to add up 6 and 7.", to="codex")                 # while that one is open
        for request in self.requests()[1:]:
            self.answered(request)
        self.passes(3)
        self.answered(next(r for r in self.requests() if r["to"] == "codex"))
        self.passes()
        self.assertEqual([b for b in self.bodies("note") if LATE.split("Claude")[0] in b], [])
        self.assertEqual(len(self.bodies("ask")), 3)

    def test_a_correction_on_the_page_reaches_the_agent_once(self):
        no = next(m["no"] for m in self.thread()["messages"] if m["kind"] == "ask")
        work_delegation.correct(self.svc, self.CID, "fix-1", no, "Add up 2 and 4.")
        self.passes(3)
        (second,) = [r for r in self.requests() if r["request_id"] != self.first["request_id"]]
        self.assertIn("Add up 2 and 4.", second["action"])
        self.answered(second)
        self.passes(3)
        self.assertEqual(len(self.requests()), 2)

    def test_a_correction_in_the_chat_that_names_the_agent_reaches_him_once(self):
        self.his_ask("Tell Claude Code to add up 2 and 4 instead.", to="claude-code")
        self.answered(self.first)
        self.passes(3)
        (second,) = [r for r in self.requests() if r["request_id"] != self.first["request_id"]]
        self.assertIn("2 and 4 instead", second["action"])
        self.answered(second)
        self.passes(3)
        self.assertEqual(len(self.requests()), 2)

    def guided(self):
        from minimoi_portal.guild_ui import agent_ask
        with mock.patch.object(agent_ask, "service", return_value=self.svc):
            return wt.guide(self.CID) + "\n" + self.svc.status_block(self.CID, teach=False)[0]

    def test_what_he_is_given_before_the_turn_states_no_ask_and_sends_him_to_the_record(self):
        """The same words whether the request was not made, waits, or was picked up: what can be stale is not in them."""
        self.answered(self.first)
        self.passes()
        self.his_ask("Ask Claude Code to add up 4 and 5.", to="claude-code")
        given = [self.guided()]
        self.passes()
        given.append(self.guided())
        second = next(r for r in self.requests() if r["request_id"] != self.first["request_id"])
        ledger.receipt(str(self.root), second["request_id"], "claude-code")
        given.append(self.guided())
        for text in given:
            self.assertIn(f"minimoi_work_threads with thread {self.ref}", text)
            for stale in (work_delegation.NOT_HANDED, "not picked up", "no receipt yet", "· picked up"):
                self.assertNotIn(stale, text)
        self.assertIn(work_delegation.WORDS["picked_up"], (self.passes(), self.read(thread=self.ref)["message"])[1])
