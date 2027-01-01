"""Who is told when it is not well, once, and never by guessing (cube slice 6). The second class needs a disposable
PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database). Nothing here reaches a phone or the network."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.cube import status, warn  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402

URL = "https://hc-ping.com/11111111-2222-3333-4444-555555555555"
NOW = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)


def doc(**inputs):
    full = {k: {"ok": v, "why": "" if v else f"{k} words"} for k, v in {"backup": True, "sources": True, **inputs}.items()}
    well, reasons = status.judge(full)
    return {"as_of": NOW.isoformat(), "well": well, "inputs": full, "reasons": reasons}


class Outside(unittest.TestCase):
    def heard(self, well, url=URL):
        calls = []
        said = warn.signal(well, {}, url_for=lambda name, env: url, get=lambda u, t: calls.append(u) or 200)
        return said, calls

    def test_only_a_true_is_a_well_and_the_failure_route_is_never_used(self):
        self.assertEqual(self.heard(True), ("sent", [URL]))
        for well in (False, None):
            self.assertEqual(self.heard(well), ("sent", [URL + "/log"]))

    def test_no_address_or_a_wrong_one_sends_nothing(self):
        self.assertEqual(self.heard(True, None), ("not_configured", []))
        self.assertEqual(self.heard(True, "https://example.com/x"), ("invalid", []))


class Sender:
    def __init__(self, *states):
        self.states, self.sent = list(states) or ["sent"], []

    def send(self, text, ref=""):
        self.sent.append((ref, text))
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if state == "crash":
            raise RuntimeError
        return {"state": state, "code": state}


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Told(PostgresFixture, unittest.TestCase):
    migrations = tuple(f"core/occurrences/sql/{n}.sql" for n in (
        "001_occurrences", "002_callers", "003_producers", "004_obligations_and_status", "005_warnings"))

    def setUp(self):
        self.sql("TRUNCATE guild.occurrences, guild.occurrence_handed, guild.owner_notices, guild.incidents RESTART IDENTITY CASCADE")
        self.record = Occurrences(self.connect)

    def sql(self, text):
        with self.guard.cursor() as cur:
            cur.execute(text)
            rows = cur.fetchall() if cur.description else None
        self.guard.commit()
        return rows

    def after(self, d, sender, minutes=0):
        return warn.after(self.record, d, sender=sender, now=NOW + timedelta(minutes=minutes), outside=lambda well, env: "sent")

    def news(self):
        return [r[0] for r in self.sql("SELECT body FROM guild.occurrences ORDER BY no")]

    def faults(self, sender):
        return [text for ref, text in sender.sent if ref.startswith("incident:")]

    def test_a_known_fault_is_told_at_once_and_once_and_its_end_is_recorded(self):
        s = Sender()
        for minutes in (0, 5, 10):
            self.after(doc(backup=False), s, minutes)
        self.assertEqual(len(self.faults(s)), 1)
        self.assertIn("backup is not well", self.faults(s)[0])
        self.after(doc(), s, 15)
        self.assertEqual(len(self.faults(s)), 1)
        self.assertEqual(len(self.news()), 2)
        self.assertTrue(self.news()[1].startswith("Over: "))
        self.after(doc(backup=False), s, 20)                              # again: a new incident, told again
        self.assertEqual(len(self.faults(s)), 2)

    def test_cannot_say_reaches_the_partners_after_half_an_hour_and_the_owner_only_from_outside(self):
        s = Sender()
        self.after(doc(sources=None), s, 0)
        self.after(doc(sources=None), s, 29)
        self.assertEqual(self.news(), [])
        self.after(doc(sources=None), s, 31)
        self.assertEqual(len(self.news()), 1)
        self.assertIn("cannot be said", self.news()[0])
        self.assertEqual(self.faults(s), [])

    def test_the_migrations_can_all_be_run_again_over_a_record_in_use(self):
        """The release runs every file again each time; none may refuse the rows a later one allowed."""
        self.after(doc(backup=False), Sender())
        for path in self.migrations:
            self.sql((ROOT / path).read_text())
        self.assertEqual(self.sql("SELECT source, sort FROM guild.occurrences"), [("status", "status")])

    def test_a_short_gap_that_ends_is_never_news(self):
        self.after(doc(sources=None), Sender(), 0)
        self.after(doc(), Sender(), 10)
        self.assertEqual(self.news(), [])

    def test_a_fault_that_becomes_unreadable_is_not_called_over(self):
        self.after(doc(backup=False), Sender(), 0)
        self.after(doc(backup=None), Sender(), 5)
        self.assertEqual(self.sql("SELECT count(*) FROM guild.incidents WHERE cause = 'backup' AND resolved_at IS NULL"), [(1,)])

    def test_an_unknown_outcome_is_never_resent_and_a_refusal_is_tried_again_later(self):
        crash, again = Sender("crash"), Sender()
        send = lambda s, key: warn.notify(self.record, s, "fault", "backup", "words", key)  # noqa: E731
        self.assertEqual((send(crash, "k-1"), send(again, "k-1"), again.sent), ("unknown", "unknown", []))
        refused = Sender("refused", "sent")
        self.assertEqual((send(refused, "k-2"), send(refused, "k-2"), len(refused.sent)), ("refused", "refused", 1))
        self.sql("UPDATE guild.owner_notices SET at = at - interval '20 minutes'")
        self.assertEqual((send(refused, "k-2"), send(refused, "k-2"), len(refused.sent)), ("sent", "sent", 2))

    def test_the_route_is_tested_once_a_day_in_daytime_and_the_status_reads_it(self):
        s = Sender()
        self.assertEqual(warn.after(self.record, doc(), sender=s, now=NOW.replace(hour=5), outside=lambda *a: "")["route"], "not now")
        self.assertEqual([self.after(doc(), s, m)["route"] for m in (0, 5)], ["sent", "sent"])
        self.assertEqual(len(s.sent), 1)
        got = self.record._run(lambda cur: status._owner_route(cur, datetime.now(timezone.utc)))
        self.assertIs(got["ok"], True)


if __name__ == "__main__":
    unittest.main()
