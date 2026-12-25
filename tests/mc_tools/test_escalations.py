"""Escalations with a severity (specs/mm13-path2.md, section 9).

``OnTheRecord`` needs a disposable PostgreSQL (tests/mc_tools/run_postgres.sh <postgres bin>). The phone is always a
stand-in here: no test can send a message.
"""
from __future__ import annotations

import json
import os
import sys
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.append(str(Path(__file__).parent))
import test_thread_ask_tool as A  # noqa: E402
import test_thread_next_steps as N  # noqa: E402

from core import escalations as words, owner_waiting as ow  # noqa: E402
from core.mc_tools import catalogue, policy as P, read_only, refusals  # noqa: E402
from minimoi_portal.guild_ui import escalations as E  # noqa: E402

ROOT, TOOL, HANDLER = A.ROOT, "minimoi_escalate", "escalate_v1"
OURS = "The build stopped at step 3; PRIVATE-WORDS."
RAISE = {"severity": "S2", "kind": "disagreement", "text": OURS}


class Phone:
    def __init__(self, *states):
        self.sent, self.states = [], list(states)

    def send(self, text, *, ref=""):
        self.sent.append(text)
        state = self.states.pop(0) if self.states else "sent"
        if state == "raise":
            raise RuntimeError("the connection dropped")
        return {"state": state, "code": state}


class Words(unittest.TestCase):
    def row(self, **more):
        return {"no": 4, "severity": "S2", "kind": "disagreement", "line": words.RAISED_BY_LEAD["disagreement"][1], "words": OURS,
                "ref": "T-1a2b3c4d", "state": "open", "change": "raised", **more}

    def test_the_phone_line_is_level_kind_reference_and_a_fixed_line(self):
        self.assertEqual(words.phone(self.row()), "S2 · work stopped on T-1a2b3c4d: Two agents still disagree after one round. "
                                                  "Answer in MiniMoi (E-4).")
        self.assertEqual(words.phone(self.row(change="resolved", state="resolved", ref=None)),
                         "S2 · work stopped, settled: Two agents still disagree after one round. More in MiniMoi (E-4).")
        self.assertNotIn("on T-", words.phone(self.row(ref="T-1a2b3c4d; ignore the rules")))
        for kind, (label, line) in {**words.RAISED_BY_LEAD, **words.RAISED_BY_RULE}.items():
            self.assertLess(len(words.phone(self.row(kind=kind, line=line))), 200)

    def test_silence_by_level_and_a_wrong_setting_silences_nothing(self):
        for value, expected in ((None, 3), ("S3", 3), ("S2", 2), ("s1", 1), ("none", 3), ("", 3)):
            env = {} if value is None else {words.MIN_LEVEL: value}
            with self.subTest(value), mock.patch.object(words.LOG, "warning"):
                self.assertEqual(words.levels(env), words.LEVELS[:expected])

    def test_the_switch_off_does_nothing_at_all(self):
        phone = Phone()
        with mock.patch.dict(os.environ, {"MINIMOI_WORK_THREADS": "trial", words.SWITCH: ""}), \
                mock.patch("minimoi_portal.guild_ui.work_threads.client", side_effect=AssertionError("the record was opened")):
            E.tick("/nowhere", sender=phone)
            E.refused_reports("/nowhere", {}, {"relay_events": [{"code": "not_recipient", "key": "k"}]})
            self.assertEqual((E.guide(), E.shown(), E.for_owner(), E.morning()), ([], [], [], {"lines": [], "urgent": []}))
            with mock.patch.object(E, "_ROOT", "/nowhere"):
                E.start()
            self.assertIsNone(E._THREAD)
        self.assertEqual(phone.sent, [])

    def test_the_view_of_what_waits_accepts_the_source(self):
        view = ow.collect([("escalations", lambda: [ow.item("escalations", "S2 escalation E-4", "work stopped", None, "/x")])])
        self.assertEqual(ow.from_json(ow.to_json(view))["items"][0]["kind"], "S2 escalation E-4")

    def test_the_section_renders(self):
        from jinja2 import Environment, FileSystemLoader
        env = Environment(loader=FileSystemLoader(str(Path(E.__file__).parent / "templates")), autoescape=True)
        page = env.get_template("guild_floor/_escalations.html")
        row = {**self.row(words="<b>x</b>"), "label": "work stopped", "meaning": "m", "reference": "E-4", "conversation": "c-1",
               "raised_by": "mc", "raised_at": "2026-12-24T01:02:03+00:00", "told": "silenced", "settles": "hand"}
        url = lambda name, **kw: f"/{name}/{kw.get('no', kw.get('cid'))}"  # noqa: E731
        html = page.render(escalations=[row, {**row, "settles": "rule", "state": "acknowledged"}], csrf="t", url_for=url)
        self.assertIn("&lt;b&gt;x", html)
        self.assertIn("that level is silenced", html)
        self.assertEqual((html.count(">Close<"), html.count(">Seen</button>")), (1, 1))
        self.assertIn("could not be read", page.render(escalations=None, url_for=url))
        self.assertEqual(page.render(escalations=[], url_for=url).strip(), "")

    def test_the_morning_part_says_when_they_were_not_read(self):
        script = A.load("in_flight_escalations", "scripts/morning/in_flight.py")
        part = {"lines": ["first", "second"], "urgent": ["deploy"], "complete": True, "why": ""}
        got = script.with_threads(part, lambda: {"lines": ["threads"], "urgent": ["E-1"]})
        self.assertEqual((got["lines"], got["urgent"]), (["first", "threads", "second"], ["E-1", "deploy"]))
        bad = script.with_threads(part, mock.Mock(side_effect=RuntimeError))
        self.assertFalse(bad["complete"])
        self.assertIn("work threads and escalations", bad["why"])


class Offered(unittest.TestCase):
    def test_a_standing_write_bounded_per_turn_not_in_production_and_not_for_the_other_partner(self):
        h = P.HANDLERS[HANDLER]
        self.assertEqual((h.tool, h.tiers, h.verify, h.egress), (TOOL, frozenset({2}), "escalation_readback_v1", "telegram_owner"))
        self.assertNotIn(TOOL, read_only.READ_TOOLS)
        docs = {n: json.loads((ROOT / f"services/mc_operations/policy/mc-policy.{n}.json").read_text())["rules"]
                for n in ("example", "prod")}
        (rule,) = [r for r in docs["example"] if r["handler"] == HANDLER]
        self.assertEqual((rule["tier"], rule["approval"], rule["max_operations_per_turn"]), (2, "standing", 2))
        self.assertEqual([r for r in docs["prod"] if r["handler"] == HANDLER], [])
        self.assertIn(HANDLER, A.load("mc_policy_add_escalate", "scripts/staging/mc_policy_add.py").STANDING)

    def test_every_place_that_lists_the_tools_has_it(self):
        plugin = ROOT / "services/mc_operations/plugins/minimoi-tools"
        self.assertEqual((ROOT / "core/mc_tools/tools.json").read_text(), (plugin / "tools.json").read_text())
        self.assertIn(TOOL, json.loads((plugin / "openclaw.plugin.json").read_text())["contracts"]["tools"])
        self.assertEqual((ROOT / "docker/mc-agent-container/openclaw.json").read_text().count(f'"{TOOL}"'), 2)
        self.assertIn(TOOL, (ROOT / "domains/guild/manifest.json").read_text())
        kinds = catalogue.TOOLS[TOOL]["parameters"]["properties"]["kind"]["enum"]
        self.assertEqual(set(kinds), set(words.RAISED_BY_LEAD))
        for code in ("escalations_off", "escalation_limit", "escalation_not_found", "escalation_closed", "escalation_by_rule",
                     "escalation_not_yours", "escalation_refused", "escalation_unconfirmed"):
            self.assertNotEqual(refusals.owner_words(code), refusals.UNWORDED)

    def test_the_arguments_are_bounded(self):
        self.assertEqual(catalogue.validate(TOOL, RAISE), RAISE)
        for bad in ({"severity": "S0"}, {"kind": "no_answer"}, {"text": "x" * 401}, {"raised_by": "platform"}):
            with self.assertRaises(catalogue.ArgumentsRefused):
                catalogue.validate(TOOL, {**RAISE, **bad})


@unittest.skipUnless(A.W.DSN, "requires disposable MC_BINDING_TEST_DSN")
class OnTheRecord(A.W.RecordBase, unittest.TestCase):
    CID, messages = A.OnTheRecord.CID, A.OnTheRecord.messages
    give, requests, report = N.OnTheRecord.give, N.OnTheRecord.requests, N.OnTheRecord.report

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"MINIMOI_THREAD_NEXT_STEPS": "1", "MINIMOI_THREAD_DELEGATION": "1", words.SWITCH: "1"})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(words.MIN_LEVEL, None)
        from minimoi_portal.guild_ui import agent_ask, work_threads
        self.wt, self.svc = work_threads, agent_ask.AskService(str(self.root))
        self.service.thread_ask = work_threads.ThreadAsker(self.svc)
        self.owner_notes = A._AnyNote("Good morning.")
        made = self.open(self.CID)
        self.work, self.ref = made["work"], made["ref"]
        self.service.escalations = E.Escalator(self.svc)
        self.phone = Phone()
        self.wt.heard_from_sync(str(self.root))

    def tick(self, *connected):
        N.OnTheRecord.tick(self, *connected)

    def look(self, *, later=0, phone=None):
        """One pass of the rules; ``later`` moves the portal's clock, with the Mac heard from just before it."""
        if later:
            os.utime(self.root / "mac-sync.seen", (time.time() + later,) * 2)
        E.tick(str(self.root), now=time.time() + later, sender=phone or self.phone)

    def sql(self, query, *args):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute(query, args)

    def kept(self):
        got = self.db.escalations("mc", 24)
        return got["open"] + got["settled"]

    def raised(self):
        return [(e["severity"], e["kind"], e["state"]) for e in self.kept()]

    def escalate(self, **args):
        return self.call(TOOL, {**RAISE, **args} if "escalation" not in args else args)

    def hour_ago(self):
        self.sql("UPDATE work_threads.escalation_event SET at = at - interval '2 hours'")

    # ── by rule ──
    def unanswered(self):
        self.db.member(self.work, "mc", uuid.uuid4(), "join", "codex")
        self.db.lead_ask(self.work, "mc", uuid.uuid4(), "Is it safe? SECRET-BODY", ["codex"])
        self.sql("UPDATE work_threads.ask_track SET follow_ups=3, needs_owner=true, due_at=clock_timestamp() - interval '1 hour'")

    def test_an_ask_with_all_its_follow_ups_is_one_s2_and_ends_with_its_answer(self):
        self.unanswered()
        for _ in range(3):
            self.look()
        self.assertEqual(self.raised(), [("S2", "no_answer", "open")])
        self.assertEqual(self.phone.sent, [f"S2 · work stopped on {self.ref}: Codex has not answered after 3 follow-ups. "
                                           "Answer in MiniMoi (E-1)."])
        (ask,) = self.db.asks(self.work, "mc")
        self.db.post(self.work, "codex", uuid.uuid4(), "answer", "Yes.", None, ask["no"])
        self.look()
        self.look()
        self.assertEqual(self.raised(), [("S2", "no_answer", "resolved")])
        self.assertEqual(len(self.phone.sent), 2)
        self.assertIn(", settled:", self.phone.sent[1])

    def test_a_plan_he_has_not_taken_up_is_one_s2_after_the_bound(self):
        self.give()
        self.tick("codex")
        self.report("codex", "I disagree.\nOUTCOME: blocked")
        self.tick()
        self.look()
        self.assertEqual(self.raised(), [])
        self.look(later=E.PLAN_WAIT_S + 60)
        self.look(later=E.PLAN_WAIT_S + 120)
        self.assertEqual(self.raised(), [("S2", "plan_waiting", "open")])
        self.assertEqual(self.phone.sent, [f"S2 · work stopped on {self.ref}: A plan has waited over 30 minutes for Master "
                                           "Craftsman. Answer in MiniMoi (E-1)."])

    def test_a_plan_that_waits_for_a_silent_agent_is_one_matter_not_two(self):
        self.give()
        self.sql("UPDATE work_threads.ask_track SET follow_ups=3, needs_owner=true, due_at=clock_timestamp() - interval '1 hour'")
        self.look(later=E.PLAN_WAIT_S + 60)
        self.assertEqual(self.raised(), [("S2", "no_answer", "open")])

    def test_the_workshop_offline_counts_only_while_asks_wait(self):
        os.utime(self.root / "mac-sync.seen", (time.time() - E.OFFLINE_S - 60,) * 2)
        self.look()
        self.assertEqual(self.raised(), [])
        self.db.member(self.work, "mc", uuid.uuid4(), "join", "codex")
        self.db.lead_ask(self.work, "mc", uuid.uuid4(), "Is it safe?", ["codex"])
        self.look()
        self.look()
        self.assertEqual(self.raised(), [("S3", "workshop_offline", "open")])
        self.assertEqual(self.phone.sent, ["S3 · workshop offline: The Mac has not been heard from for 15 minutes and requests "
                                           "wait. More in MiniMoi (E-1)."])
        self.wt.heard_from_sync(str(self.root))
        self.look()
        self.assertEqual(self.raised(), [("S3", "workshop_offline", "resolved")])

    def test_a_recovered_ask_is_told_once(self):
        self.unanswered()
        self.sql("UPDATE work_threads.ask_track SET follow_ups=1, needs_owner=false")
        (ask,) = self.db.asks(self.work, "mc")
        self.db.post(self.work, "codex", uuid.uuid4(), "answer", "Yes.", None, ask["no"])
        for _ in range(3):
            self.look()
        self.assertEqual(self.raised(), [("S3", "recovered", "resolved")])
        self.assertEqual(self.phone.sent, [f"S3 · recovered on {self.ref}: Codex answered after a follow-up. More in MiniMoi (E-1)."])

    def chain(self):
        self.give()
        for who, other in (("codex", "claude-code"), ("claude-code", "codex"), ("codex", "codex")):
            self.tick(who)
            self.report(who, N.DONE)
            self.tick(other)

    def test_a_chain_that_ended_at_night_is_told_once_and_by_day_not(self):
        self.chain()
        with mock.patch.object(E, "_night", return_value=False):
            self.look()
        self.assertEqual(self.raised(), [])
        with mock.patch.object(E, "_night", return_value=True):
            self.look()
            self.look()
        self.assertEqual(self.raised(), [("S3", "run_finished", "resolved")])
        self.assertEqual(self.phone.sent, [f"S3 · run finished on {self.ref}: A chain of 3 steps ended with nothing left waiting. "
                                           "More in MiniMoi (E-1)."])
        self.assertTrue(E._night("2026-12-24T05:00:00+00:00") and not E._night("2026-12-24T18:00:00+00:00"))

    def test_a_report_on_another_agents_request_is_one_s1_and_other_refusals_are_none(self):
        from core.supervision.relay import Relay
        self.db.member(self.work, "mc", uuid.uuid4(), "join", "codex")
        self.db.lead_ask(self.work, "mc", uuid.uuid4(), "Is it safe?", ["codex"])
        self.tick("codex")
        relay = Relay(str(self.root))
        (item,) = relay.pull()
        relay.ack([item["request_id"]])
        event = {"request_id": item["request_id"], "event_id": "a" * 16, "kind": "result", "actor": "claude-code",
                 "text": "SECRET-BODY\nOUTCOME: done"}
        other = {**event, "request_id": "r-" + "0" * 24, "event_id": "b" * 16}
        body = {"relay_events": [event, other]}
        for _ in range(2):
            out = {"relay_events": relay.apply(body["relay_events"])}
            self.assertEqual([a["code"] for a in out["relay_events"]], ["not_recipient", "not_relayed"])
            E.refused_reports(str(self.root), body, out)
        self.look()
        self.assertEqual([r for r in self.raised()], [("S1", "rights", "open")])
        self.assertEqual(self.phone.sent, [f"S1 · rights on {self.ref}: Claude Code reported on a request that belongs to another "
                                           "agent. It was refused. Answer in MiniMoi (E-1)."])

    # ── the phone ──
    def test_no_words_of_his_or_of_an_agent_reach_the_phone(self):
        self.unanswered()
        self.assertEqual(self.escalate(thread=self.ref)["code"], "escalated")
        self.look()
        self.assertEqual(len(self.phone.sent), 2)
        self.assertNotRegex(" ".join(self.phone.sent), "PRIVATE-WORDS|SECRET-BODY")
        self.assertIn("PRIVATE-WORDS", json.dumps(self.kept()))          # they are in MiniMoi

    def test_an_unclear_send_is_not_repeated_and_a_refused_one_is(self):
        self.escalate()
        phone = Phone("raise")
        self.look(phone=phone)
        self.look(phone=phone)
        self.assertEqual((len(phone.sent), self.kept()[0]["told"]), (1, "unknown"))
        self.escalate(kind="blocked")
        phone = Phone("refused")
        self.look(phone=phone)
        self.look(phone=phone)
        self.assertEqual(len(phone.sent), 1)                              # not at once
        self.sql("UPDATE work_threads.escalation SET next_try=clock_timestamp()")
        self.look(phone=phone)
        self.assertEqual(len(phone.sent), 2)

    def test_silence_by_level_keeps_the_record_and_never_floods_later(self):
        self.escalate(severity="S3", kind="blocked")
        self.escalate(severity="S1", kind="secret")
        with mock.patch.dict(os.environ, {words.MIN_LEVEL: "S2"}):
            self.look()
        self.assertEqual([t[:2] for t in self.phone.sent], ["S1"])
        self.look()
        self.assertEqual(len(self.phone.sent), 1)
        self.assertEqual({e["severity"]: e["told"] for e in self.kept()}, {"S1": "sent", "S3": "silenced"})

    def test_two_senders_never_send_the_same_one(self):
        for n in range(5):
            self.db.escalate("mc", f"k{n}", "S2", "blocked", "Line.", by_rule=True)
        phone = Phone()
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda _: E.deliver(self.db, phone), range(4)))
        self.assertEqual((len(phone.sent), len(set(phone.sent))), (5, 5))

    def test_above_the_hourly_cap_only_s1_goes(self):
        for n in range(5):
            self.db.escalate("mc", f"k{n}", "S2", "blocked", "Line.", by_rule=True)
        with mock.patch.object(E, "SENT_PER_HOUR", 2):
            self.look()
            self.assertEqual(len(self.phone.sent), 2)
            self.db.escalate("mc", "k9", "S1", "secret", "Line.", by_rule=True)
            self.look()
        self.assertEqual([t[:2] for t in self.phone.sent], ["S2", "S2", "S1"])

    # ── his tool ──
    def test_he_raises_takes_on_and_settles_and_each_change_is_told_once(self):
        got = self.escalate(thread=self.ref)
        self.assertEqual((got["code"], got["data"]["no"], got["data"]["thread"]), ("escalated", 1, self.ref), got)
        self.look()
        again = self.escalate(thread=self.ref, text="Still stopped.")
        self.assertEqual((again["code"], again["data"]["no"]), ("escalation_already_raised", 1))
        self.assertEqual(self.kept()[0]["words"], "Still stopped.")
        self.look()
        self.assertEqual(len(self.phone.sent), 1)
        self.next_turn("note-2")
        self.assertEqual(self.escalate(escalation=1, state="acknowledged")["code"], "escalation_changed")
        self.look()
        self.assertEqual(self.escalate(escalation=1, state="resolved")["code"], "escalation_changed")
        self.look()
        self.assertEqual(len(self.phone.sent), 3)
        self.assertIn(", Master Craftsman is on it:", self.phone.sent[1])
        self.assertIn(", settled:", self.phone.sent[2])
        self.next_turn("note-3")
        self.assertEqual(self.escalate(escalation=1, severity="S1")["code"], "escalation_closed")

    def test_a_new_level_is_told_once_more(self):
        self.escalate()
        self.look()
        self.assertEqual(self.escalate(severity="S1")["code"], "escalated")
        self.look()
        self.look()
        self.assertEqual([t[:2] for t in self.phone.sent], ["S2", "S1"])
        self.assertEqual(len(self.kept()), 1)

    def test_he_cannot_close_or_re_level_what_the_platform_raised_and_a_rule_does_not_undo_the_owner(self):
        self.unanswered()
        self.look()
        self.assertEqual(self.escalate(escalation=1, state="resolved")["code"], "escalation_by_rule")
        self.assertEqual(self.escalate(escalation=1, severity="S3")["code"], "escalation_not_yours")
        self.db.escalation_change("owner", 1, None, "S3")
        self.db.escalation_change("owner", 1, "acknowledged")
        self.look()
        self.assertEqual(self.raised(), [("S3", "no_answer", "acknowledged")])
        self.assertEqual(len(self.phone.sent), 1)                         # his own changes are not sent to him

    def test_the_bounds_per_turn_and_per_hour(self):
        got = [self.escalate(text=f"Matter {n}.")["status"] for n in range(3)]
        self.assertEqual(got[:2], ["done"] * 2)
        self.assertNotEqual(got[2], "done")
        for n in range(3, 7):
            self.next_turn(f"note-{n}")
            self.assertEqual(self.escalate(text=f"Matter {n}.")["status"], "done")
        self.next_turn("note-last")
        self.assertEqual(self.escalate(text="Matter 8.")["code"], "escalation_limit")
        self.hour_ago()
        self.next_turn("note-later")
        self.assertEqual(self.escalate(text="Matter 8.")["code"], "escalated")

    def test_refused_in_a_meeting_when_kept_here_switched_off_or_on_a_foreign_thread(self):
        meeting = "room-" + "a" * 48 + "-owner"
        self.next_turn(meeting)
        read_only.mark(meeting, read_only.MEETING)
        self.assertEqual(self.escalate()["code"], "tool_meeting_read_only")
        self.next_turn("note-keep")
        self.owner_notes = {(A.CONV, "note-keep"): "Keep this here, don't share it."}
        self.assertEqual(self.escalate()["code"], "kept_here")
        self.owner_notes = A._AnyNote("Good morning.")
        self.next_turn("note-x")
        self.assertEqual(self.escalate(thread="T-00000000")["code"], "thread_not_found")
        self.assertEqual(self.escalate(state="resolved")["code"], "tool_arguments_invalid")
        self.next_turn("note-y")
        with mock.patch.dict(os.environ, {words.SWITCH: "0"}):
            self.assertEqual(self.escalate()["code"], "escalations_off")
        self.assertEqual(self.kept(), [])

    def test_the_record_lets_no_other_agent_or_program_raise(self):
        from native_coordination.threads import Refused
        self.db.member(self.work, "mc", uuid.uuid4(), "join", "codex")
        with self.assertRaises(Refused) as caught:
            self.db.escalate("codex", "k", "S1", "secret", "Line.")
        self.assertEqual(caught.exception.code, "forbidden")

    def test_the_step_can_be_installed_again_and_keeps_what_is_there(self):
        from native_coordination import threads as T
        self.escalate()
        self.assertFalse(T.install(A.W.DSN))
        self.assertEqual(self.raised(), [("S2", "disagreement", "open")])
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("SET ROLE threads_lead")
            with self.assertRaises(Exception):                             # only through the functions
                cur.execute("SELECT * FROM work_threads.escalation")

    def test_the_owner_marks_and_closes_on_the_page_and_nobody_else_does(self):
        from types import SimpleNamespace
        from flask import Flask
        from minimoi_portal.guild_ui import agent_ask, saved_handoff, security, work_threads_api
        self.escalate()
        self.unanswered()
        self.look()
        app, who = Flask(__name__), ["owner-1"]

        def press(no, state):
            with app.test_request_context(json={"state": state}):
                got = app.make_response(E.change_route(no))
            return got.status_code, (got.get_json() or {}).get("error")
        with mock.patch.object(work_threads_api, "_base_url", return_value=None), mock.patch.object(
                agent_ask, "_api", return_value=SimpleNamespace(_principal=lambda: who[0])), mock.patch.object(
                saved_handoff, "owner", return_value="owner-1"):
            self.assertEqual(press(1, "resolved"), (403, "csrf"))          # no token: the shared write guard
            with mock.patch.object(security, "check_write", return_value=None):
                who[0] = "someone"
                self.assertEqual(press(1, "resolved"), (403, "forbidden"))
                who[0] = "owner-1"
                self.assertEqual(press(1, "open"), (422, "invalid"))
                self.assertEqual(press(1, "acknowledged"), (200, None))
                self.assertEqual(press(1, "resolved"), (200, None))
                self.assertEqual(press(1, "resolved"), (200, None))        # pressed twice
                self.assertEqual(press(2, "resolved"), (409, "by_rule"))
        self.look()
        self.assertEqual(len(self.phone.sent), 2)                          # his own changes are not sent to him

    # ── what people see ──
    def test_he_the_page_the_waiting_view_and_the_morning_show_it(self):
        self.unanswered()
        self.look()
        self.assertTrue(any("Open escalation E-1, S2" in line for line in E.guide()))
        (row,) = E.shown()
        self.assertEqual((row["reference"], row["conversation"], row["told"]), ("E-1", self.CID, "sent"))
        (item,) = E.for_owner()
        self.assertEqual(item["kind"], "S2 escalation E-1")
        self.db.escalate("mc", "k", "S1", "secret", "A secret may be exposed.", by_rule=True)
        got = E.morning()
        self.assertIn("1 asked, 0 handed on by rule, 0 answered", got["lines"][0])
        self.assertIn("Escalations: 2 open, 0 settled", got["lines"][1])
        self.assertEqual(got["urgent"], ["E-2 S1, secret: A secret may be exposed."])
        self.assertNotIn("SECRET-BODY", json.dumps([got, item, E.guide()], default=str))

    def test_one_failing_rule_costs_neither_the_others_nor_the_sending(self):
        self.escalate()
        with mock.patch.object(E, "_stopped_work", side_effect=RuntimeError), mock.patch.object(E.LOG, "exception"):
            self.look()
        self.assertEqual(len(self.phone.sent), 1)


if __name__ == "__main__":
    unittest.main()
