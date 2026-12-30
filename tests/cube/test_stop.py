"""A stop holds with the database down, survives a restart, and never fails open (cube slice 7). What it bars in each
approval system is tested beside that system: tests/minimoi_actions/test_receipts_postgres.py and
tests/mc_delegation_dispatcher/test_dispatcher_v2_postgres.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import stop  # noqa: E402


class Stop(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "stops.json"
        self.env = {stop.FILE: str(self.path)}

    def why(self, **names):
        return stop.reason(environ=self.env, **names)

    def test_no_setting_asks_nothing_and_a_missing_or_broken_file_stops_everything(self):
        self.assertIsNone(stop.reason(environ={}))
        self.assertEqual(self.why(), stop.UNREADABLE)
        for text in ("", "{}", '{"schema":"minimoi.stops.v1","revision":1,"stops":[{"kind":"other","id":"x"}]}',
                     '{"schema":"minimoi.stops.v1","revision":0,"stops":[]}',
                     '{"schema":"minimoi.stops.v1","revision":1,"stops":[{"kind":"work","id":"no spaces"}]}',
                     '{"schema":"minimoi.stops.v1","revision":1,"stops":[{"kind":"installation","id":"mac"}]}'):
            self.path.write_text(text)
            self.assertEqual(self.why(), stop.UNREADABLE, text)

    def test_each_scope_bars_what_it_names_and_nothing_else(self):
        stop.create(self.path)
        self.assertIsNone(self.why(work=("T-1",), seat=("codex",)))
        stop.put(self.path, "work", "T-1", "owner")
        stop.put(self.path, "seat", "codex", "owner")
        self.assertEqual(self.why(work=("w-uuid", "T-1")), "stopped_work")
        self.assertEqual(self.why(work=("T-2",), seat=("codex",)), "stopped_seat")
        self.assertIsNone(self.why(work=("codex",), seat=("T-1", None)))
        stop.put(self.path, "installation", "", "owner")
        self.assertEqual(self.why(work=("T-2",)), "stopped_installation")

    def test_a_stop_is_kept_until_lifted_and_both_are_on_record(self):
        stop.create(self.path)
        self.assertEqual([stop.put(self.path, "work", "T-1", "owner")["revision"] for _ in range(2)], [2, 2])
        with self.assertRaises(stop.StopError):
            stop.lift(self.path, "work", "T-2", "owner")
        with self.assertRaises(stop.StopError):
            stop.create(self.path)                                    # never over a file that is there
        doc = stop.lift(self.path, "work", "T-1", "owner")
        self.assertEqual((doc["stops"], doc["history"][0]["lifted_by"]), ([], "owner"))
        self.assertIsNone(self.why(work=("T-1",)))

    def test_a_stop_that_cannot_be_written_stops_everything_and_says_so(self):
        stop.create(self.path)
        with mock.patch.object(stop, "_write", side_effect=OSError(28, "No space left on device")), \
                self.assertRaisesRegex(stop.StopError, "EVERYTHING is stopped"):
            stop.put(self.path, "work", "T-1", "owner")
        self.assertEqual(self.why(), stop.UNREADABLE)
        self.assertTrue(Path(str(self.path) + ".aside").exists())      # what it held is not lost

    def test_a_stop_that_could_be_neither_written_nor_moved_says_not_stopped(self):
        stop.create(self.path)
        with mock.patch.object(stop, "_write", side_effect=OSError(30, "Read-only file system")), \
                mock.patch.object(stop.os, "replace", side_effect=OSError(30, "Read-only file system")), \
                self.assertRaisesRegex(stop.StopError, "^NOT STOPPED"):
            stop.put(self.path, "work", "T-1", "owner")
        self.assertIsNone(self.why(work=("T-1",)))                    # and that is the truth

    def test_a_file_that_cannot_be_read_is_reported_as_not_known(self):
        class NoTables:
            def execute(self, *_):
                pass

            def fetchone(self):
                return {"there": False}
        self.assertIn("not known", stop.standing(NoTables(), self.env)["say"])
        stop.create(self.path)
        self.assertEqual(stop.standing(NoTables(), self.env)["say"], "Not stopped.")

    def test_a_merge_is_asked_about_when_handed_out_and_again_just_before_it_runs(self):
        from minimoi_portal.guild_ui import work_threads as wt
        client = mock.Mock()
        client.claim.return_value, client.start.return_value = {"no": 3}, True
        client.read.return_value = {"work": {"ref": "T-1a2b3c4d"}}
        folder = self.path.parent
        with mock.patch.object(wt, "client", return_value=client), mock.patch.object(wt.release, "restricted", return_value=False), \
                mock.patch.object(wt, "_runner_mark", return_value=str(folder / "mark")):
            start = lambda: wt.effect_start("w-uuid", 3, 4, "x-uuid", "target")  # noqa: E731
            self.assertTrue(start())
            client.read.assert_not_called()                           # with no stop file nothing is looked up
            with mock.patch.dict("os.environ", self.env):
                stop.create(self.path)
                self.assertEqual((wt.effect_claim(folder), start()), ({"no": 3}, True))
                stop.put(self.path, "work", "T-1a2b3c4d", "owner")    # after it was handed out
                self.assertIs(start(), False)
                stop.put(self.path, "installation", "", "owner")
                self.assertIsNone(wt.effect_claim(folder))
        self.assertEqual((client.claim.call_count, client.start.call_count), (1, 2))

    def test_the_command_works_with_no_database(self):
        def run(*args):
            return subprocess.run([sys.executable, str(ROOT / "scripts/operations/stop.py"), "--file", str(self.path), *args],
                                  capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(run("show").returncode, 1)
        self.assertEqual(run("create").returncode, 0)
        self.assertEqual(json.loads(run("set", "installation", "--by", "owner").stdout)["stops"][0]["kind"], "installation")
        self.assertEqual(self.why(), "stopped_installation")
        self.assertEqual(run("lift", "installation", "--by", "owner").returncode, 0)
        self.assertIsNone(self.why())


if __name__ == "__main__":
    unittest.main()
