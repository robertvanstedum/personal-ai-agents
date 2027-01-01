"""Builders in a meeting know the ongoing work, and nothing that is not theirs to know (core/occurrences/meeting.py and its door).
The first class needs a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
import contextlib
import io
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from flask import Flask  # noqa: E402
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.occurrences import meeting  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402
from minimoi_portal.guild_ui import meeting_work  # noqa: E402

NOW = datetime.now(timezone.utc).replace(microsecond=0)


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Known(PostgresFixture, unittest.TestCase):
    migrations = ("core/supervision/sql/001_supervision.sql", "core/occurrences/sql/001_occurrences.sql",
                  "core/occurrences/sql/002_callers.sql", "core/occurrences/sql/003_producers.sql",
                  "core/occurrences/sql/004_obligations_and_status.sql", "core/occurrences/sql/008_exchange_request.sql")

    def setUp(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.occurrences, guild.obligations, guild.occurrence_handed, guild.occurrence_readers RESTART IDENTITY CASCADE")
        self.guard.commit()
        self.record = Occurrences(self.connect)
        self.n = 0

    def put(self, author, body, *, source="note", to="", hours=1, readers=("mc", "cos"), name=None, **relations):
        self.n += 1
        sort = {"note": "note", "exchange": "message", "file": "file revision", "release": "release"}[source]
        return self.record.ingest(source, name or f"{source}-{self.n}", "", sort, author=author, recipient=to, body=body, readers=readers,
                                  happened_at=NOW - timedelta(hours=hours), relations=relations)["no"]

    def test_each_seat_gets_its_own_work_first_and_the_others_after(self):
        self.put("codex", "I repaired the restore drill.", topic="restore")
        self.put("claude-code", "I rebuilt the meeting page.", topic="meeting page")
        self.put("mc", "Please review the cube.", source="exchange", to="grok", entry="ask", request="r-1")
        for seat, own, other in (("codex", "restore drill", "meeting page."), ("claude-code", "meeting page.", "restore drill")):
            mine, theirs = meeting.view(self.record, seat, now=NOW).split("What the others did lately")
            self.assertIn(own, mine)
            self.assertNotIn(other, mine)
            self.assertIn(other, theirs)
            self.assertIn("Please review the cube", theirs)
        self.assertLessEqual(len(mine + theirs), meeting.MAX_CHARS + 400)

    def test_long_talk_never_pushes_out_the_files_and_the_release(self):
        for i in range(12):
            self.put(("codex", "claude-code", "grok")[i % 3], f"entry {i} " + "word " * 400)
        self.put("", "", source="file", name="initiatives/INIT-1/handoff.md")
        self.put("", "Release 1.4 went out", source="release")
        text = meeting.view(self.record, "codex", "entry word", NOW)
        self.assertIn("handoff.md", text)
        self.assertIn("Last release:\n", text)
        self.assertLessEqual(len(text), meeting.MAX_CHARS + 200)

    def test_what_is_not_build_work_or_is_private_never_appears_by_any_way(self):
        hidden = [self.put("robert", "zebra said by the owner"), self.put("cos", "zebra to mc", source="exchange", to="mc", entry="ask"),
                  self.put("codex", "zebra for one partner only", readers=("mc",)),
                  self.put("codex", "zebra and the owner's career"), self.put("codex", "zebra", topic="Recruiter call"),
                  self.put("claude-code", "zebra, a job description before an interview"), self.put("claude-code", "zebra: Ann (his wife) helps"),
                  self.put("", "", source="file", name="private/zebra.md"),
                  self.put("", "", source="file", name="initiatives/INIT-1/zebra_career_plan.md")]
        kept = self.put("codex", "zebra crossing in the build")
        text = meeting.view(self.record, "codex", "zebra crossing build", NOW) + meeting.find(self.record, "zebra", now=NOW)
        self.assertIn(f"o-{kept}", text)
        for no in hidden:
            self.assertNotIn(f"o-{no})", text)
            self.assertIn("no entry", meeting.entry(self.record, no, now=NOW))

    def test_a_busy_host_does_not_cost_the_meeting_what_the_message_is_about(self):
        """Staging, 1 January 2027: under load the search passed the 600 ms of a live conversation in three of eight turns."""
        from core.cube import where
        kept = self.put("codex", "zebra crossing in the build", hours=100)
        for i in range(6):
            self.put("codex", f"other work {i}")
        slow = where.MENTIONS.replace("WITH seen", "WITH slow AS MATERIALIZED (SELECT pg_sleep(0.9)), seen", 1).replace(
            "FROM guild.occurrences WHERE source IN", "FROM guild.occurrences CROSS JOIN slow WHERE source IN", 1)
        with mock.patch.object(where, "MENTIONS", slow):
            with self.assertRaises(Exception):
                where.mentioned(self.record, "mc", "zebra crossing build", NOW)
            self.assertIn(f"o-{kept}", meeting.view(self.record, "codex", "zebra crossing build", NOW))

    def test_search_takes_every_word_pages_and_is_honest_about_nothing(self):
        for i in range(8):
            self.put("codex", f"swap number {i} of the portal", hours=i + 1)
        first, second = meeting.find(self.record, "portal swap", now=NOW), meeting.find(self.record, "portal swap", 6, now=NOW)
        self.assertIn("offset 6", first)
        self.assertEqual((first.count("\n- "), second.count("\n- ")), (6, 2))
        self.assertIn("does not prove", meeting.find(self.record, "portal giraffe", now=NOW))
        self.assertIn("does not prove", meeting.find(self.record, "100%_portal", now=NOW))
        for bad in ("", None, "x"):
            with self.assertRaises(ValueError):
                meeting.find(self.record, bad)

    def test_the_planning_files_come_with_the_record_and_never_hold_it_up(self):
        no = self.put("codex", "the zebra step")
        named = self.put("", "", source="file", name="initiatives/INIT-1/zebra.md")

        class Files:
            wait = 0

            def find(self, words):
                time.sleep(self.wait)
                return "FILES " + " ".join(words)

            def open(self, path, offset):
                return f"OPENED {path} {offset}"
        files = Files()
        text = meeting.find(self.record, "zebra step", now=NOW, files=files)
        self.assertIn(f"o-{no}", text)
        self.assertIn("FILES zebra step", text)
        self.assertIn("FILES giraffe", meeting.find(self.record, "giraffe", now=NOW, files=files))
        self.assertNotIn("FILES", meeting.find(self.record, "zebra", 6, now=NOW, files=files))
        self.assertIn("OPENED initiatives/INIT-1/zebra.md 0", meeting.entry(self.record, named, now=NOW, files=files))
        self.assertEqual("OPENED a/b.md 9", meeting.entry(self.record, "a/b.md", 9, files=files))
        files.wait = 0.5
        with mock.patch.object(meeting, "FILES_S", 0.05):
            self.assertIn("unknown, not nothing", meeting.find(self.record, "zebra", now=NOW, files=files))

    def test_an_entry_is_read_whole_in_parts_and_nothing_is_marked(self):
        no = self.put("codex", "a" * meeting.PAGE + "THE END")
        self.assertIn(f"offset {meeting.PAGE}", meeting.entry(self.record, no, now=NOW))
        self.assertTrue(meeting.entry(self.record, no, meeting.PAGE, now=NOW).endswith("THE END"))
        with self.guard.cursor() as cur:
            cur.execute("SELECT (SELECT count(*) FROM guild.occurrence_handed) + (SELECT count(*) FROM guild.occurrence_readers)")
            self.assertEqual(cur.fetchone()[0], 0)
        self.guard.commit()

    def test_an_open_ask_names_who_owes_it(self):
        ask = self.put("claude-code", "Review the swap", source="exchange", to="codex", entry="ask", request="r-9")
        hidden = self.put("claude-code", "Review this", source="exchange", to="codex", entry="ask", request="r-8", readers=("mc",))
        with self.guard.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_schema='guild' AND table_name='obligations' "
                        "AND is_nullable='NO' AND column_default IS NULL")
            needed = {r[0] for r in cur.fetchall()}
            for no in (ask, hidden):
                row = {"ask_ref": no, "goal": f"goal {no}", "asked_by": "claude-code", "owed_by": "codex", "asked_at": NOW, "state": "open",
                       "readers": ["mc", "cos"], "source": "exchange"}
                row |= {k: f"x{no}" for k in needed - set(row)}
                cur.execute(f"INSERT INTO guild.obligations ({','.join(row)}) VALUES ({','.join(['%s'] * len(row))})", list(row.values()))
        self.guard.commit()
        text = meeting.view(self.record, "grok-build", now=NOW)
        self.assertIn("Codex owes Claude Code", text)
        self.assertNotIn(f"goal {hidden}", text)


class Broken:
    def _run(self, *a, **k):
        raise OSError("down")


TURN, CLAIM, ROOM = ("%08d-0000-0000-0000-000000000000" % n for n in (1, 2, 3))
TEAM = [{"id": "robert"}, {"id": "mc"}, {"id": "codex", "standing": "workshop_agent"}]


class Door(unittest.TestCase):
    def setUp(self):
        self.asked, self.members, self.turn, self.status = [], TEAM, {}, 200
        test = self

        class Records:
            def __init__(self, token):
                self.token = token

            def call(self, method, path, body=None, key=None):
                test.asked.append((self.token, method, path, body))
                turn = {"id": TURN, "claim_id": CLAIM, "room": ROOM, "state": "running", "addressee": "codex", "room_members": test.members,
                        "trigger": {"text": "codex you here?"}, **test.turn}
                return test.status, {"dispatch": True, "turn": turn} if test.status == 200 else {}
        app = Flask(__name__)
        env = {"MINIMOI_MEETING_WORK": "1", "RECORDS_BACKEND": "http://minimoi-records:18880"}
        self.assertFalse(meeting_work.attach(app, {**env, "MINIMOI_MEETING_WORK": "0"}))
        self.assertTrue(meeting_work.attach(app, env, records_for=Records, open_record=lambda: Broken()))
        self.client = app.test_client(use_cookies=False)

    def ask(self, headers=None, **body):
        body = {"turn_id": TURN, "claim_id": CLAIM, "room": ROOM, "op": "view", **body}
        return self.client.post(meeting_work.PATH, json=body, headers={"Authorization": "Bearer " + "k" * 40, **(headers or {})})

    def test_records_is_asked_with_the_callers_own_key(self):
        with contextlib.redirect_stdout(io.StringIO()) as log:
            r = self.ask()
        self.assertEqual((r.status_code, log.getvalue()), (200, "meeting work: codex view\n"))
        self.assertEqual(self.asked, [("k" * 40, "POST", f"/turns/{TURN}/heartbeat", {"claim_id": CLAIM, "intent": "dispatch", "snapshot": True})])
        self.assertIn("unknown, not nothing", r.get_json()["text"])          # every part unreadable, and said so

    def test_a_guest_or_an_agent_without_standing_ends_it(self):
        for members in (TEAM + [{"id": "friend"}], [{"id": "robert"}, {"id": "codex"}], [], None):
            self.members = members
            self.assertEqual((self.ask().status_code, self.ask(op="find", words="cube").get_json()["error"]), (403, "not_only_the_team"))

    def test_only_the_seats_own_running_turn(self):
        for turn in ({"state": "claimed"}, {"addressee": "mc"}, {"addressee": "robert"}, {"room": TURN}, {"claim_id": TURN}):
            self.turn = turn
            self.assertEqual(self.ask().status_code, 409, turn)
        self.turn, self.status = {}, 404
        self.assertEqual(self.ask().status_code, 403)

    def test_no_browser_no_key_no_odd_request(self):
        self.assertEqual(self.ask(headers={"Cookie": "session=x"}).status_code, 403)
        self.assertEqual(self.ask(headers={"Origin": "https://dev.minimoi.ai"}).status_code, 403)
        self.assertEqual(self.ask(headers={"Authorization": "Bearer short"}).status_code, 401)
        self.assertEqual(self.ask(turn_id="../x").status_code, 400)
        self.assertEqual(self.asked, [])
        for body in ({"op": "delete"}, {"op": "open", "number": "1 or 1"}, {"op": "open", "number": True}, {"op": "find"}):
            self.assertEqual(self.ask(**body).status_code, 400, body)


if __name__ == "__main__":
    unittest.main()
