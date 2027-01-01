"""The task service's own record is outside this database, so it is asked, and its answer is believed only while it is
renewed. Needs a disposable PostgreSQL (MC_BINDING_TEST_DSN, an mc12_test_* database)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))
from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core.cube import status  # noqa: E402
from core.occurrences import producers  # noqa: E402
from core.occurrences.store import Occurrences  # noqa: E402

NOTHING = {"unconfirmed": 0, "oldest_at": None, "complete": True}


class Service:
    def __init__(self, **answer):
        self.answer = {**NOTHING, **answer}

    def unconfirmed_effects(self):
        return self.answer


def ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class Asked(PostgresFixture, unittest.TestCase):
    migrations = ("core/occurrences/sql/001_occurrences.sql", "core/occurrences/sql/003_producers.sql",
                  "core/occurrences/sql/009_effect_readings.sql", "core/occurrences/sql/009_effect_readings.sql")

    def setUp(self):
        self.empty()
        self.addCleanup(self.empty)                  # other classes judge a status in this same database
        self.record = Occurrences(self.connect)

    def empty(self):
        with self.guard.cursor() as cur:
            cur.execute("TRUNCATE guild.effect_readings, guild.occurrence_sources")
        self.guard.commit()

    def says(self, later=0):
        now = datetime.now(timezone.utc) + timedelta(minutes=later)
        return self.record._run(lambda cur: status._task_service(cur, now))

    def ask(self, **answer):
        return producers.look(self.record, {"tasks": lambda r: producers.tasks(r, Service(**answer))})["tasks"]

    def test_never_asked_is_not_known_and_an_answer_of_nothing_is(self):
        self.assertEqual(self.says(), (None, False))
        self.assertEqual(self.ask(), 0)
        self.assertEqual(self.says(), (None, True))

    def test_an_answer_that_is_not_renewed_stops_counting(self):
        self.ask()
        self.assertEqual(self.says(later=16), (None, False))

    def test_only_an_effect_quiet_for_fifteen_minutes_is_late(self):
        self.ask(unconfirmed=1, oldest_at=ago(5))
        self.assertEqual(self.says(), (None, True))
        self.ask(unconfirmed=2, oldest_at=ago(40))
        oldest, known = self.says()
        self.assertTrue(known)
        self.assertEqual(oldest.isoformat(), self.record._run(lambda cur: cur.execute(
            "SELECT oldest_at FROM guild.effect_readings") or cur.fetchone())["oldest_at"].isoformat())

    def test_a_partial_answer_is_never_all_clear(self):
        self.ask(complete=False)
        self.assertEqual(self.says(), (None, False))
        self.ask(complete=False, unconfirmed=1, oldest_at=ago(40))
        self.assertEqual((self.says()[0] is None, self.says()[1]), (False, False))

    def test_an_answer_that_is_not_understood_changes_nothing_and_is_not_heard(self):
        for bad in ({"unconfirmed": "0"}, {"unconfirmed": True}, {"unconfirmed": -1}, {"unconfirmed": 1}, {"complete": None}):
            self.assertIsNone(self.ask(**bad), bad)
        self.assertEqual((self.says(), self.record.sources()), ((None, False), {}))


if __name__ == "__main__":
    unittest.main()
