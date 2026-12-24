"""An ask the owner makes in Master Craftsman's chat goes out while MINIMOI_THREAD_DELEGATION_SINCE is set, or everybody who
reads the thread is told that it did not (specs/mm13-path2.md, section 12.9).

Runs on a disposable PostgreSQL (tests/mc_tools/run_postgres.sh <postgres bin>). All text is synthetic."""
from __future__ import annotations

import os
import sys
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.append(str(Path(__file__).parent))
import test_career_mark as C  # noqa: E402
import test_work_threads_tool as W  # noqa: E402

from core import agent_requests as ar  # noqa: E402
from core.agent_requests import ledger  # noqa: E402
from minimoi_portal.guild_ui import work_delegation, work_threads as wt  # noqa: E402

START = "Start a career thread and ask Claude Code to add up 2 and 3."


def stamp(**ago):
    return (datetime.now(timezone.utc) - timedelta(**ago)).isoformat()


@unittest.skipUnless(W.DSN, "requires disposable MC_BINDING_TEST_DSN")
class ChatAsk(C.InTheChat, unittest.TestCase):
    def setUp(self):
        super().setUp()
        for who in ("claude-code", "codex"):
            ledger.arm(str(self.root), who)

    def since(self, value):
        env = mock.patch.dict(os.environ, {"MINIMOI_THREAD_DELEGATION": "1", "MINIMOI_THREAD_DELEGATION_SINCE": value})
        env.start()
        self.addCleanup(env.stop)

    def requests(self):
        return [ar.load(str(self.root), rid)["request"] for rid in ledger._all_ids(str(self.root))]

    def answered(self, request):
        ledger.receipt(str(self.root), request["request_id"], request["to"])
        ledger.result(str(self.root), request["request_id"], request["to"], "5")

    def passes(self, n=2):
        for _ in range(n):
            wt.tick(str(self.root), send=True)

    def test_an_ask_in_the_message_that_marks_the_thread_is_sent_once_with_the_rules(self):
        self.since(stamp(days=1))
        self.his_ask(START, to="claude-code")
        self.passes()
        (sent,) = self.requests()
        self.assertEqual((sent["to"], sent["thread"], sent["action"].count(C.RULES)), ("claude-code", self.ref, 1))
        self.answered(sent)
        self.passes()
        self.assertEqual([m["body"] for m in self.thread()["messages"] if m["kind"] == "answer"], ["5"])
        self.assertEqual(len(self.requests()), 1)

    def test_so_are_the_first_ask_of_a_conversation_and_a_later_one(self):
        self.since(stamp(days=1))
        self.his_ask("Ask Claude Code to add up 2 and 3.", to="claude-code")
        self.passes()
        self.answered(self.requests()[0])
        self.passes()
        self.his_ask("Ask Claude Code to add up 4 and 5.", to="claude-code")
        self.passes()
        self.assertEqual(sorted("4 and 5" in r["action"].split("The whole thread")[0] for r in self.requests()), [False, True])
        self.assertEqual([r["action"].count(C.RULES) for r in self.requests()], [0, 0])

    def test_the_staging_cases_read_the_real_record(self):
        """T6 and T7 (tests/uat) judge what the portal really returns, and the host's half counts what the ledger really holds."""
        import contextlib
        import io
        import json
        sys.path.append(str(Path(__file__).parents[1] / "uat"))
        import staging_uat as uat
        import staging_uat_host as host

        def facts():
            view = wt.view(self.svc, self.CID)
            asks = [m for m in view["messages"] if m["kind"] == "ask"]
            no = asks[0]["no"]
            requests = [{"stage": d["stage"]} for d in ar.for_conversation(str(self.root), self.CID)]
            return view, {"thread": view["thread"]["ref"], "asks": asks, "requests": requests, "stands": view["asks"], "presence": "connected",
                          "answer": uat.answer_to(view["messages"], no), "asked_back": uat.asked_back(view["messages"], no)}
        self.since(stamp(days=1))
        self.his_ask(START, to="claude-code")
        view, found = facts()
        self.assertEqual(view["thread"]["domain"], "career")
        self.assertIn(work_delegation.NOT_HANDED, uat.match_chat_ask(found, "claude-code", 5)["problems"][0])
        self.passes()
        self.assertIn("not handed over", uat.match_chat_ask(facts()[1], "claude-code", 5)["problems"][0])
        (sent,) = self.requests()
        ledger.receipt(str(self.root), sent["request_id"], "claude-code")
        ledger.result(str(self.root), sent["request_id"], "claude-code", "The sum.\nRESULT: 5")
        self.passes()
        self.assertTrue(uat.match_chat_ask(facts()[1], "claude-code", 5)["ok"])
        before = facts()[0]["thread"]["head"]
        self.says(uat.TAKE_MARK_OFF)
        view, _ = facts()
        self.assertEqual((view["thread"]["domain"], [(m["kind"], m["author"]) for m in uat.messages_after(view, before)]),
                         ("platform", [("system", "owner")]))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"GUILD_QUEUE_PATH": str(self.root.parent / "build_queue.json")}), \
                mock.patch.object(sys, "argv", ["-c", self.CID, self.ref]), contextlib.redirect_stdout(out):
            exec(host.REQUESTS, {})
        checks = host.request_checks({"T7": self.CID}, {"T7": {"asks": [found["asks"][0]["no"]], "thread": self.ref}}, {"T7": json.loads(out.getvalue())})
        self.assertEqual([k for k, v in checks.items() if not v["ok"]], [], checks)

    def test_a_pickup_that_does_not_come_is_followed_up(self):
        self.since(stamp(days=1))
        self.his_ask(START, to="claude-code")
        with mock.patch.object(work_delegation, "PICKUP_S", 5):
            self.passes(1)
        self.assertIsNotNone(self.db.asks(self.thread()["work"]["id"], "mc")[0]["due_at"])
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("UPDATE work_threads.ask_track SET due_at = now() - interval '1 second'")
        self.passes(3)
        self.assertEqual(len([m for m in self.thread()["messages"] if "has not picked up ask" in m["body"]]), 1)

    def test_an_ask_from_before_the_start_is_never_sent_and_everybody_is_told(self):
        self.his_ask("Ask Codex to add up 2 and 3.")
        self.since(stamp(seconds=0))
        no = self.db.asks(self.thread()["work"]["id"], "mc")[0]["no"]
        self.passes()
        self.assertEqual(self.requests(), [])
        self.assertIsNone(self.db.asks(self.thread()["work"]["id"], "mc")[0]["due_at"])                # nor adopted
        view = wt.view(self.svc, self.CID)
        self.assertEqual([w["state"] for w in view["waiting"]], [work_delegation.NOT_SENT])
        self.assertEqual([(a["not_sent"], a["words"]) for a in view["asks"]], [(True, work_delegation.NOT_SENT)])
        for args in ({}, {"thread": self.ref}):
            self.assertIn(work_delegation.NOT_SENT, self.read(**args)["message"])
        self.assertEqual(self.guided().count(f"The ask in message {no} to Codex: {work_delegation.NOT_SENT}."), 1)
        # Asked again, in the chat or as a correction on the page, it goes out: once each.
        work_delegation.correct(self.svc, self.CID, "fix-1", no, "Add up 2 and 4.")
        self.passes()
        (sent,) = self.requests()
        self.assertIn("Add up 2 and 4.", sent["action"])

    def guided(self):
        from minimoi_portal.guild_ui import agent_ask
        with mock.patch.object(agent_ask, "service", return_value=self.svc):
            return wt.guide(self.CID)

    def test_he_reads_not_handed_over_until_a_request_was_made(self):
        self.since(stamp(days=1))
        self.his_ask(START, to="claude-code")
        read = self.read(thread=self.ref)
        self.assertIn(work_delegation.NOT_HANDED, read["message"])
        self.assertIs(read["data"]["asks"][0]["handed_over"], False)
        self.assertIn(work_delegation.NOT_HANDED, self.guided())
        self.passes()
        read = self.read(thread=self.ref)
        self.assertNotIn(work_delegation.NOT_HANDED, read["message"] + self.guided())
        self.assertIs(read["data"]["asks"][0]["handed_over"], True)

    def test_without_a_usable_start_nothing_is_recorded_and_he_is_told(self):
        for value in ("soon", stamp(days=-1)):
            self.since(value)
            (made,) = self.svc.ask({"id": self.CID}, {"text": "Ask Codex to add up 2 and 3."}, "note-1", ["codex"])
            self.assertEqual((made["ok"], self.thread()), (False, None))
            self.assertIn("Nothing was recorded", self.svc.words([made]))

    def test_a_corrected_report_that_is_asked_for_goes_out_too(self):
        self.since(stamp(days=1))
        self.his_ask("Ask Codex to add up 2 and 3.")
        self.passes()
        first = self.requests()[0]
        with mock.patch.dict(os.environ, {"MINIMOI_ENV": "staging", "MINIMOI_THREAD_RECHECK": "1"}):
            self.db.post(self.thread()["work"]["id"], "owner", uuid.uuid4(), "note", "Use 2 and 4.")
            self.answered(first)
            self.passes()
        self.assertEqual(len(self.requests()), 2)

    def test_it_is_sent_on_a_record_without_step_18_too(self):
        from native_coordination import threads as T
        self.since(stamp(days=1))
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("DROP FUNCTION work_threads.track_v2(text,text,integer,timestamptz)")
        self.his_ask(START, to="claude-code")
        self.passes()
        self.assertEqual(len(self.requests()), 1)
        self.assertFalse(T.install(W.DSN))
        self.passes(1)
        self.assertEqual(self.db.track("mc", 300, datetime.now(timezone.utc)), 0)
