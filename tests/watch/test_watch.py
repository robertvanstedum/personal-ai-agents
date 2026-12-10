"""The outside watcher (INIT-2026-0029 block 4). No network: fetch, clock and sender are passed in."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from core.jobs import alert  # noqa: E402
from scripts.watch import install_mac, watch  # noqa: E402

BASE = "https://minimoi.ai"
NOW = datetime(2026, 12, 11, 7, 0, tzinfo=ZoneInfo("America/Chicago"))
SITE = {"base": BASE, "offline_reference": "https://reference.invalid/",
        "cases": [{"id": "home", "path": "/", "expect": "public", "contains": "mini-moi"},
                  {"id": "app-guild", "path": "/app/guild", "expect": "private"},
                  {"id": "preview-x", "path": "/static/preview/x.html", "expect": "gone"}]}
HEALTHY = {BASE + "/": (200, "", b"<title>mini-moi</title>"),
           BASE + "/app/guild": (302, BASE + "/login?next=/app/guild", b""),
           BASE + "/static/preview/x.html": (404, "", b"")}


def getter(answers):
    return lambda url: answers.get(url, (None, "", b""))


def no_sleep(_):
    return None


class SiteCases(unittest.TestCase):
    def judge(self, expect, status, location="", body=b""):
        return watch.judge_site({"expect": expect, "contains": "mini-moi"}, BASE, status, location, body)

    def test_public(self):
        self.assertEqual(self.judge("public", 200, body=b"mini-moi"), "ok")
        self.assertEqual(self.judge("public", 200, body=b"error code 1033"), "wrong_content")
        self.assertEqual(self.judge("public", 502), "status_502")
        self.assertEqual(self.judge("public", None), "no_answer")

    def test_private(self):
        for status in watch.CLOSED:
            self.assertEqual(self.judge("private", status), "ok")
        self.assertEqual(self.judge("private", 302, "/login?next=/x"), "ok")
        self.assertEqual(self.judge("private", 302, BASE + "/login"), "ok")
        self.assertEqual(self.judge("private", 200), "open_signed_out")
        self.assertEqual(self.judge("private", 302, "/dashboard"), "status_302")
        self.assertEqual(self.judge("private", 302, "https://elsewhere.example/login"), "status_302")
        self.assertEqual(self.judge("private", 500), "status_500")

    def test_gone(self):
        self.assertEqual(self.judge("gone", 404), "ok")
        self.assertEqual(self.judge("gone", 200), "still_served")
        self.assertEqual(self.judge("gone", 302, "/tour"), "status_302")

    def test_one_slow_answer_is_not_a_failure(self):
        calls = []

        def flaky(url):
            calls.append(url)
            return (None, "", b"") if calls.count(url) == 1 and url == BASE + "/" else HEALTHY[url]

        self.assertEqual(set(watch.check_site(SITE, get=flaky, sleep=no_sleep).values()), {"ok"})

    def test_no_network_judges_nothing(self):
        self.assertIsNone(watch.check_site(SITE, get=getter({}), sleep=no_sleep))

    def test_site_down_with_a_working_network_is_a_failure(self):
        got = watch.check_site(SITE, get=getter({SITE["offline_reference"]: (200, "", b"")}), sleep=no_sleep)
        self.assertEqual(set(got.values()), {"no_answer"})


class Records(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.record = {"id": "morning-record", "path": str(self.folder / "morning-{date}.json"), "due": "06:30"}
        self.file = self.folder / "morning-2026-12-11.json"

    def write(self, document):
        self.file.write_text(document if isinstance(document, str) else json.dumps(document), "utf-8")

    def check(self, now=NOW):
        return watch.check_record(self.record, now)

    def test_missing_after_the_due_time_only(self):
        self.assertEqual(self.check(NOW.replace(hour=6, minute=29)), "not_due")
        self.assertEqual(self.check(NOW.replace(hour=6, minute=30)), "missing")

    def test_not_expected_before_it_starts(self):
        self.record["active_from"] = "2026-12-12"
        self.assertEqual(self.check(), "not_due")

    def test_present(self):
        self.write({"date": "2026-12-11", "gathered_at": "2026-12-11T12:00:00Z"})
        self.assertEqual(self.check(), "ok")

    def test_yesterdays_content_under_todays_name(self):
        self.write({"date": "2026-12-10", "gathered_at": "2026-12-10T06:00:00-06:00"})
        self.assertEqual(self.check(), "wrong_date")
        self.write({"date": "2026-12-11", "gathered_at": "2026-12-10T06:00:00-06:00"})
        self.assertEqual(self.check(), "wrong_date")

    def test_half_written(self):
        self.write("{")
        self.assertEqual(self.check(), "unreadable")


class Alerts(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.state = self.folder / "state.json"
        self.config = {"records": [{"id": "morning-record", "due": "06:30",
                                    "path": str(self.folder / "morning-{date}.json")}]}
        self.said = []

    def run_once(self, now=NOW, answer=alert.SENT, send=True):
        def sender(text):
            self.said.append(text)
            return answer

        return watch.run(self.config, self.state, send=send, now=now, sender=sender, out=lambda _: None)

    def test_told_once_then_daily_then_recovery(self):
        self.assertEqual(self.run_once()["sent"], "sent")
        self.assertIn("morning-record: missing", self.said[-1])
        self.assertEqual(self.run_once(NOW + timedelta(minutes=15))["sent"], "not_needed")
        self.assertEqual(self.run_once(NOW + timedelta(days=1))["sent"], "sent")
        (self.folder / "morning-2026-12-12.json").write_text(
            json.dumps({"date": "2026-12-12", "gathered_at": "2026-12-12T06:00:00-06:00"}), "utf-8")
        self.assertEqual(self.run_once(NOW + timedelta(days=1, minutes=15))["sent"], "sent")
        self.assertIn("OK again: morning-record", self.said[-1])
        self.assertEqual(json.loads(self.state.read_text("utf-8")), {})

    def test_a_failed_send_is_retried(self):
        self.assertEqual(self.run_once(answer=alert.NOT_SENT)["sent"], "not_sent")
        self.assertEqual(self.run_once(NOW + timedelta(minutes=15))["sent"], "sent")

    def test_without_send_nothing_is_sent_or_remembered(self):
        self.run_once(send=False)
        self.assertEqual(self.said, [])
        self.assertFalse(self.state.exists())

    def test_the_message_survives_the_sender_unchanged_and_fits(self):
        results = {f"preview-curator-reading-room-{n}": "still_served" for n in range(40)}
        state, failing, _ = watch.plan({}, results, NOW)
        message = watch.words(state, failing, ["home", "about"], NOW, drill=True)
        self.assertLessEqual(len(message), alert.MAX_CHARS)
        self.assertEqual(alert.clean(message), message)
        self.assertTrue(message.startswith("DRILL"))
        self.assertIn("40 check(s) FAILED", message)
        self.assertIn("more", message)

    def test_offline_keeps_what_was_known(self):
        self.config = {"site": SITE}
        watch.save_state(self.state, {"home": {"code": "status_502", "since": "2026-12-11T00:00:00Z",
                                               "told": "2026-12-11T00:00:00Z"}})
        outcome = watch.run(self.config, self.state, send=True, now=NOW, get=getter({}), sleep=no_sleep,
                            sender=lambda text: alert.SENT)
        self.assertTrue(outcome["offline"])
        self.assertIn("home", json.loads(self.state.read_text("utf-8")))


class ShippedConfigAndInstall(unittest.TestCase):
    def test_ids_are_unique_and_safe_to_send(self):
        for name in ("watch.json", "watch_drill.json"):
            config = json.loads((REPO / "config" / name).read_text("utf-8"))
            cases = config["site"]["cases"] + config["records"]
            ids = [case["id"] for case in cases]
            self.assertEqual(len(ids), len(set(ids)), name)
            for case_id in ids:
                self.assertRegex(case_id, r"^[a-z0-9-]{1,40}$")
            for case in config["site"]["cases"]:
                self.assertIn(case["expect"], ("public", "private", "gone"))
                if case["expect"] == "public":
                    self.assertTrue(case["contains"])

    def test_the_installed_copy_runs_on_its_own(self):
        release = Path(tempfile.mkdtemp())
        install_mac.copy_release(release)
        config = release / "empty.json"
        config.write_text("{}", "utf-8")
        done = subprocess.run([sys.executable, "-B", str(release / "scripts/watch/watch.py"), "check",
                               "--config", str(config)], capture_output=True, text=True, cwd=release,
                              env={"PATH": "/usr/bin:/bin"})
        self.assertEqual(done.returncode, 0, done.stderr)


if __name__ == "__main__":
    unittest.main()
