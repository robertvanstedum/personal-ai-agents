"""Run exclusively against the disposable Slice 1 lab. Each test resets its data."""
import unittest

from ms import common, infra, ledger
from ms.session import Session


class NotificationBoundaries(unittest.TestCase):
    def setUp(self):
        start = common.at_local("2026-12-18", "09:00")
        infra.reset_run(self._testMethodName, 71, start, profile="realistic")
        self.s = Session()
        self.addCleanup(self.s.close)

    def emit(self, machine, at, active=True, dispatch=True):
        self.s.emit(f"L-{machine:04}", [(100, 1)] if active else [], at=at, dispatch=dispatch)

    def messages(self):
        return [m["body"] for m in ledger.build(self.s.conn)["provider"] if m["recipient"] == "Dana"]

    def fill(self, count=6):
        for n in range(1, count + 1):
            self.emit(n, "09:01")
            self.s.acknowledge(40 + n, "Dana")

    def cycle(self):
        self.emit(1, "09:01")
        self.s.hold_sends()
        self.emit(1, "09:02", False)
        self.emit(1, "09:03")
        self.emit(1, "09:04", False)

    def test_final_clear_survives_superseded_return(self):
        self.cycle()
        self.s.release_sends()
        self.assertEqual(len(self.messages()), 2)
        self.assertIn("no longer reported as of 09:04", self.messages()[-1])

    def test_latest_return_replaces_queued_transitions(self):
        self.cycle()
        self.emit(1, "09:05")
        self.s.release_sends()
        self.assertEqual(len(self.messages()), 2)
        self.assertIn("cleared 09:04 and returned 09:05", self.messages()[-1])

    def prepare_summary(self):
        self.fill()
        self.emit(7, "09:03")
        self.emit(8, "09:04")
        self.s.advance(to="09:10")

    def test_pending_summary_survives_first_clear(self):
        self.prepare_summary()
        self.s.goto(self.s.local("09:11"), dispatch=False)
        self.emit(7, "09:11:01", False, dispatch=False)
        self.s.pipe.drain()
        self.assertEqual(self.messages()[6:], ["North Pit · 1 more alarm, see the list."])

    def check_summary(self, cleared):
        self.prepare_summary()
        self.s.hold_sends()
        self.s.advance(to="09:11")
        for n in cleared:
            self.emit(n, "09:11:01", False)
        self.s.release_sends()
        expected = [] if len(cleared) == 2 else ["North Pit · 1 more alarm, see the list."]
        self.assertEqual(self.messages()[6:], expected)
        covered = self.s.conn.execute(
            "SELECT case_id FROM intents WHERE recipient='Dana' AND summarised ORDER BY seq"
        ).fetchall()
        self.assertEqual([r["case_id"] for r in covered], [40 + n for n in (7, 8) if n not in cleared])

    def test_first_clears_after_claim(self):
        self.check_summary([7])

    def test_second_clears_after_claim(self):
        self.check_summary([8])

    def test_all_clear_after_claim(self):
        self.check_summary([7, 8])

    def test_withdrawal_leaves_last_slot_free(self):
        self.fill(5)
        self.s.hold_sends()
        self.emit(6, "09:02")
        self.emit(6, "09:03", False)
        self.s.release_sends()
        self.emit(7, "09:04")
        self.assertEqual(len(self.messages()), 6)
        self.assertIn("L-0007", self.messages()[-1])

    def test_deferred_clear_keeps_identity(self):
        self.fill()
        self.emit(1, "09:02", False)
        original = self.s.conn.execute("SELECT intent_id FROM intents WHERE purpose='cleared'").fetchone()
        self.s.advance(to="09:11")
        self.assertEqual(len(self.messages()), 7)
        self.assertIn("no longer reported as of 09:02", self.messages()[-1])
        sent = self.s.conn.execute("SELECT intent_id FROM intents WHERE purpose='cleared' AND handed_off").fetchone()
        self.assertEqual(original, sent)

    def test_mixed_hold_separates_clear_and_alarm(self):
        self.fill()
        self.emit(7, "09:02")
        self.emit(1, "09:03", False)
        self.s.advance(to="09:11")
        self.assertEqual(len(self.messages()), 8)
        self.assertIn("no longer reported as of 09:03", self.messages()[6])
        self.assertIn("1 more alarm", self.messages()[7])

    def test_return_retracts_deferred_clear(self):
        self.fill()
        self.emit(1, "09:02", False)
        self.emit(1, "09:03")
        self.s.advance(to="09:11")
        self.assertEqual(self.messages()[6:], ["North Pit · 1 more alarm, see the list."])

    def test_window_starts_when_delayed_batch_leaves(self):
        self.s.hold_sends()
        for n in range(1, 7):
            self.emit(n, "09:01")
        self.s.advance(to="09:10")
        self.assertFalse(self.messages())
        self.s.release_sends()
        self.emit(7, "09:11:01")
        self.s.advance(to="09:19:59")
        self.assertEqual(len(self.messages()), 6)
        self.s.advance(to="09:20")
        self.assertEqual(self.messages()[6:], ["North Pit · 1 more alarm, see the list."])


if __name__ == "__main__":
    unittest.main(verbosity=2)
