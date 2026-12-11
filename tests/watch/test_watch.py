"""The outside watcher (INIT-2026-0029 block 4). No network: fetch, clock and sender are passed in."""
from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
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

    def test_owed_from_the_due_time(self):
        self.record["active_from"] = "2026-12-11"
        self.assertEqual(self.check(NOW.replace(hour=6, minute=29)), "not_due")
        self.assertEqual(self.check(NOW.replace(hour=6, minute=30)), "missing")

    def test_yesterdays_miss_is_still_reported_in_the_small_hours(self):
        self.assertEqual(self.check(NOW.replace(day=12, hour=2)), "missing")
        self.write({"date": "2026-12-11", "created_at": "2026-12-11T12:00:00Z"})
        self.assertEqual(self.check(NOW.replace(day=12, hour=2)), "ok")

    def test_one_overwritten_object_gathered_before_the_due_time(self):
        self.record["path"] = str(self.file)
        self.write({"date": "2026-12-11", "created_at": "2026-12-11T05:30:00-06:00"})
        self.assertEqual(self.check(NOW.replace(hour=6)), "ok")

    def test_not_expected_before_it_starts(self):
        self.record["active_from"] = "2026-12-12"
        self.assertEqual(self.check(), "not_due")

    def test_present(self):
        self.write({"date": "2026-12-11", "created_at": "2026-12-11T12:00:00Z"})
        self.assertEqual(self.check(), "ok")

    def test_yesterdays_content_under_todays_name(self):
        self.write({"date": "2026-12-10", "created_at": "2026-12-10T06:00:00-06:00"})
        self.assertEqual(self.check(), "stale")
        self.write({"date": "2026-12-11", "created_at": "2026-12-10T06:00:00-06:00"})
        self.assertEqual(self.check(), "stale")

    def test_half_written(self):
        self.write("{")
        self.assertEqual(self.check(), "unreadable")


class RemoteRecords(unittest.TestCase):
    def read(self, returncode, stdout="", stderr=""):
        done = subprocess.CompletedProcess([], returncode, stdout, stderr)
        with mock.patch.object(watch.subprocess, "run", return_value=done) as ran:
            got = watch.read_record("s3://bucket/key.json")
        self.assertEqual(ran.call_args.args[0][:3], ["aws", "s3", "cp"])
        return got

    def test_found_missing_and_unreadable_are_told_apart(self):
        self.assertEqual(self.read(0, "{}"), ("{}", ""))
        self.assertEqual(self.read(1, stderr="An error occurred (403) when calling HeadObject"), (None, "missing"))
        self.assertEqual(self.read(1, stderr="An error occurred (404) when calling HeadObject"), (None, "missing"))
        self.assertEqual(self.read(255, stderr="Unable to locate credentials"), (None, "unreadable"))


class Report(unittest.TestCase):
    def test_the_reading_for_the_daily_brief(self):
        answers = dict(HEALTHY)
        answers[BASE + "/app/guild"] = (200, "", b"board")
        got = watch.site_report({"site": SITE}, NOW, "staging", get=getter(answers), sleep=no_sleep)
        self.assertEqual((got["schema"], got["ok"], got["checks_total"], got["source"]),
                         ("minimoi.watch.public_site.v1", False, 3, "staging"))
        self.assertEqual(got["failed"], [{"check": "app-guild", "url": BASE + "/app/guild",
                                          "detail": "open_signed_out"}])

    def test_no_network_is_not_reported_as_fine(self):
        got = watch.site_report({"site": SITE}, NOW, "staging", get=getter({}), sleep=no_sleep)
        self.assertFalse(got["ok"])
        self.assertEqual(got["failed"][0]["detail"], "no_network")


class Disk(unittest.TestCase):
    DISK = {"id": "mac-disk", "path": "/data", "fail_below_gb": 5, "recover_above_gb": 7}

    def setUp(self):
        self.state = Path(tempfile.mkdtemp()) / "state.json"
        self.said = []

    def usage(self, free_gb):
        return lambda path: mock.Mock(free=round(free_gb * 1024 ** 3))

    def run_once(self, free_gb, minutes=0):
        def sender(text):
            self.said.append(text)
            return alert.SENT

        return watch.run({"disks": [self.DISK]}, self.state, send=True, now=NOW + timedelta(minutes=minutes),
                         usage=self.usage(free_gb), sender=sender, out=lambda _: None)["sent"]

    def test_fails_below_five_and_recovers_only_above_seven_with_the_figure(self):
        self.assertEqual(self.run_once(5.0), "not_needed")
        self.assertEqual(self.run_once(2.77, 15), "sent")
        self.assertIn("mac-disk: 2.7 GB free, below 5", self.said[-1])
        self.assertEqual(self.run_once(6.5, 30), "not_needed")
        self.assertEqual(self.run_once(7.0, 45), "not_needed")
        self.assertEqual(self.run_once(8.4, 60), "sent")
        self.assertIn("OK again: mac-disk (8.4 GB free)", self.said[-1])
        self.assertEqual([alert.clean(text) for text in self.said], self.said)

    def test_once_a_day_while_it_lasts_with_the_figure_of_the_day(self):
        self.run_once(4.0)
        self.assertEqual(self.run_once(3.0, 15), "not_needed")
        self.assertEqual(self.run_once(6.2, 24 * 60), "sent")
        self.assertIn("mac-disk: 6.2 GB free, needs over 7", self.said[-1])

    def test_the_recovery_figure_survives_a_long_message(self):
        previews = {f"preview-curator-reading-room-{n}": "still_served" for n in range(18)}
        state, failing, _ = watch.plan({}, previews, NOW)
        for recovered in (["mac-disk"], ["mac-disk"] + [f"preview-german-{n}" for n in range(18)]):
            message = watch.words(state, failing, recovered, NOW, notes={"mac-disk": "8.4 GB free"})
            self.assertIn("mac-disk (8.4 GB free)", message)
            self.assertLessEqual(len(message), alert.MAX_CHARS)
        message = watch.words({}, [], ["mac-disk"] + list(previews), NOW, notes={"mac-disk": "8.4 GB free"})
        self.assertIn("OK again: mac-disk (8.4 GB free), 18 check(s)", message)

    def test_a_volume_that_cannot_be_read_is_not_fine(self):
        def gone(path):
            raise OSError

        self.assertEqual(watch.check_disk(self.DISK, failing=False, usage=gone), ("unreadable", ""))


class Releases(unittest.TestCase):
    RELEASE = {"id": "main-release", "repo": "o/r", "workflow": "deploy.yml", "branch": "main", "wait_minutes": 90}
    API = "https://api.github.com/repos/o/r/actions"

    def get(self, runs, jobs=None, code=200):
        """``runs`` newest first: (id, conclusion or None while going, minutes old)."""
        listed = [{"id": number, "event": "push", "head_sha": f"{number:08d}abc", "conclusion": conclusion,
                   "status": "completed" if conclusion else "in_progress",
                   "created_at": watch.status.iso(NOW - timedelta(minutes=age))} for number, conclusion, age in runs]
        self.asked = []

        def get(url):
            self.asked.append(url)
            if "/jobs" in url:
                number = int(url.split("/runs/")[1].split("/")[0])
                names = (jobs or {}).get(number, {})
                return code, "", json.dumps({"jobs": [{"name": k, "conclusion": v} for k, v in names.items()]}).encode()
            return code, "", json.dumps({"workflow_runs": listed}).encode()

        return get

    def check(self, runs, **kwargs):
        return watch.check_release(self.RELEASE, NOW, get=self.get(runs, **kwargs))

    def test_a_later_success_carries_the_earlier_changes(self):
        self.assertEqual(self.check([(3, "success", 5), (2, "cancelled", 20), (1, "failure", 40)]), "ok")
        self.assertEqual(len(self.asked), 1)

    def test_a_superseded_run_never_alerts(self):
        self.assertEqual(self.check([(3, None, 5), (2, "cancelled", 6), (1, "success", 40)]), "not_due")
        self.assertEqual(self.check([(3, None, 200), (2, "cancelled", 201), (1, "success", 300)]), "not_due")

    def test_the_latest_run_failed(self):
        self.assertEqual(self.check([(2, "failure", 20), (1, "success", 40)]), "00000002 failure, not deployed")
        self.assertEqual(self.check([(3, "cancelled", 5), (2, "failure", 20), (1, "success", 40)]),
                         "00000003 cancelled, not deployed")      # nothing newer, so nothing superseded it
        self.assertEqual(self.check([(3, "failure", 20), (2, "cancelled", 25), (1, "success", 40)]),
                         "00000003 failure, not deployed")

    def test_a_newer_run_still_going_is_waited_for_but_not_for_ever(self):
        self.assertEqual(self.check([(3, None, 10), (2, "failure", 20), (1, "success", 40)]), "not_due")
        self.assertEqual(self.check([(3, None, 91), (2, "failure", 95), (1, "success", 200)]),
                         "00000002 failure, not deployed")

    def test_a_re_run_is_not_a_recovery(self):
        self.assertEqual(self.check([(2, None, 500), (1, "success", 900)]), "not_due")
        state, _, _ = watch.plan({}, {"main-release": "00000002 failure, not deployed"}, NOW)
        _, failing, recovered = watch.plan(state, {"main-release": "not_due"}, NOW)
        self.assertEqual((failing, recovered), ([], []))

    def test_deployed_even_though_the_run_failed_afterwards(self):
        self.assertEqual(self.check([(2, "failure", 5), (1, "success", 40)], jobs={2: {"deploy": "success"}}), "ok")
        self.assertEqual(self.check([(2, "failure", 5)], jobs={2: {"deploy": "failure", "notify": "success"}}),
                         "00000002 failure, not deployed")

    def test_github_refusing_is_not_fine(self):
        self.assertEqual(self.check([(1, "success", 5)], code=403), "unreadable")

    def test_a_full_disk_does_not_stop_the_message(self):
        said = []

        def sender(text):
            said.append(text)
            return alert.SENT

        def full(path, state):
            raise OSError(28, "No space left on device")

        with mock.patch.object(watch, "save_state", full), contextlib.suppress(OSError):
            watch.run({"releases": [self.RELEASE]}, Path(tempfile.mkdtemp()) / "state.json", send=True, now=NOW,
                      get=self.get([(2, "failure", 5), (1, "success", 40)]), sender=sender, out=lambda _: None)
        self.assertEqual(len(said), 1)

    def test_one_refusal_is_not_told_but_a_long_silence_is(self):
        state, said = Path(tempfile.mkdtemp()) / "state.json", []

        def run_once(code, minutes):
            def sender(text):
                said.append(text)
                return alert.SENT

            return watch.run({"releases": [self.RELEASE]}, state, send=True, now=NOW + timedelta(minutes=minutes),
                             get=self.get([(1, "success", 5)], code=code), sender=sender, out=lambda _: None)["sent"]

        self.assertEqual(run_once(200, 0), "not_needed")
        self.assertEqual(run_once(403, 15), "not_needed")
        self.assertEqual(run_once(403, 6 * 60), "sent")
        self.assertIn("main-release: unreadable", said[-1])
        self.assertEqual(run_once(200, 6 * 60 + 15), "sent")
        self.assertIn("OK again: main-release", said[-1])

    def test_the_message_survives_the_sender(self):
        state, failing, _ = watch.plan({}, {"main-release": "5443273a cancelled, not deployed"}, NOW)
        message = watch.words(state, failing, [], NOW)
        self.assertIn("main-release: 5443273a cancelled, not deployed", message)
        self.assertEqual(alert.clean(message), message)


class Offline(unittest.TestCase):
    def test_a_remote_record_is_not_judged_without_a_network(self):
        def down(url):
            raise OSError("no network")

        config = {"site": {"base": "https://x", "offline_reference": "https://y",
                           "cases": [{"id": "home", "path": "/", "expect": "public"}]},
                  "records": [{"id": "remote", "path": "s3://b/k.json", "due": "00:00"},
                              {"id": "local", "path": "/nowhere/k.json", "due": "00:00"}]}
        state, said = Path(tempfile.mkdtemp()) / "state.json", []

        def sender(text):
            said.append(text)
            return alert.NOT_SENT

        with mock.patch.object(watch.subprocess, "run", side_effect=AssertionError("must not read")):
            outcome = watch.run(config, state, send=True, now=NOW, get=lambda url: (None, "", b""),
                                sleep=lambda _: None, sender=sender, out=lambda _: None)
        self.assertTrue(outcome["offline"])
        self.assertEqual(outcome["results"], {"local": "missing"})
        self.assertNotIn("remote", watch.load_state(state))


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
            json.dumps({"date": "2026-12-12", "created_at": "2026-12-12T06:00:00-06:00"}), "utf-8")
        self.assertEqual(self.run_once(NOW + timedelta(days=1, minutes=15))["sent"], "sent")
        self.assertIn("OK again: morning-record", self.said[-1])
        self.assertEqual(json.loads(self.state.read_text("utf-8")), {})

    def test_a_failed_send_is_retried(self):
        self.assertEqual(self.run_once(answer=alert.NOT_SENT)["sent"], "not_sent")
        self.assertEqual(self.run_once(NOW + timedelta(minutes=15))["sent"], "sent")

    def test_a_failure_that_clears_before_a_send_works_is_still_reported(self):
        self.run_once(answer=alert.NOT_SENT)
        (self.folder / "morning-2026-12-11.json").write_text(
            json.dumps({"date": "2026-12-11", "gathered_at": "2026-12-11T06:50:00-06:00"}), "utf-8")
        self.assertEqual(self.run_once(NOW + timedelta(minutes=15))["sent"], "sent")
        self.assertIn("OK again: morning-record", self.said[-1])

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
            cases = config["site"]["cases"] + config["records"] + config.get("disks", []) + config.get("releases", [])
            ids = [case["id"] for case in cases]
            self.assertEqual(len(ids), len(set(ids)), name)
            for case_id in ids:
                self.assertRegex(case_id, r"^[a-z0-9-]{1,40}$")
            for case in config["site"]["cases"]:
                self.assertIn(case["expect"], ("public", "private", "gone"))
                if case["expect"] == "public":
                    self.assertTrue(case["contains"])

    def test_private_cases_name_real_portal_routes(self):
        """A mistyped path falls to the catch-all, which asks for sign-in, so the case could never fail."""
        try:
            from minimoi_portal.app import app
        except ImportError as error:                                # the portal's packages are not everywhere
            self.skipTest(str(error))
        adapter = app.url_map.bind("minimoi.ai")
        elsewhere = {"curator-library", "records", "guild-next", "guild-next-api"}   # catch-all or mounted by setting
        config = json.loads((REPO / "config" / "watch.json").read_text("utf-8"))
        for case in config["site"]["cases"]:
            if case["expect"] == "private" and case["id"] not in elsewhere:
                self.assertNotEqual(adapter.match(case["path"])[0], "curator_static_passthrough", case["path"])

    def test_the_drill_runs_once_and_not_at_login(self):
        job = install_mac.drill_agent(Path("/r"), Path("/h"), "python3")
        self.assertNotIn("StartInterval", job)
        self.assertIn("--drill", job["ProgramArguments"])
        self.assertNotEqual(job["Label"], install_mac.LABEL)

    def test_an_offline_run_is_not_a_success(self):
        root = Path(tempfile.mkdtemp())
        with mock.patch.dict("os.environ", {"MINIMOI_JOBS_ROOT": str(root)}):
            watch.write_status({"results": {}, "offline": True, "sent": "not_needed"}, NOW)
        document = json.loads((root / "outside-watch.json").read_text("utf-8"))
        self.assertEqual((document["state"], document["last_success_at"]), ("warn", None))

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


class CannotReach(unittest.TestCase):
    """11 Dec: a Wi-Fi reset connections to the site alone. One sentence, not a hundred failed checks."""
    CONFIG = {"site": {"base": "https://minimoi.ai", "offline_reference": "https://ref",
                       "cases": [{"id": f"page-{n}", "path": f"/{n}", "expect": "private"} for n in range(101)]}}

    def run_once(self, state, up, at, said):
        def get(url):
            if url == "https://ref" or up:
                return 403, "", b""
            return None, "", b""

        def sender(text):
            said.append(text)
            return alert.SENT

        return watch.run(self.CONFIG, state, send=True, now=NOW + timedelta(minutes=at), get=get, sleep=lambda _: None,
                         sender=sender, out=lambda _: None)

    def test_one_sentence_when_the_site_alone_gives_no_answer_and_one_when_it_answers_again(self):
        state, said = Path(tempfile.mkdtemp()) / "state.json", []
        self.assertEqual(self.run_once(state, False, 0, said)["results"], {"site-reach": "unreachable"})
        self.assertIn("this Mac cannot reach minimoi.ai (the internet works), so job runners on it cannot pick up work.",
                      said[0])
        self.assertIn("The site may be down, or this network may block it.", said[0])
        self.assertNotIn("FAILED", said[0])
        self.assertEqual(alert.clean(said[0]), said[0])
        self.assertEqual(self.run_once(state, False, 15, said)["sent"], "not_needed")
        self.assertEqual(self.run_once(state, True, 30, said)["results"]["site-reach"], "ok")
        self.assertIn("this Mac can reach minimoi.ai again.", said[-1])
        self.assertNotIn("OK again", said[-1])
        self.assertNotIn("site-reach", self.run_once(state, True, 45, said)["results"])

    def test_other_failures_are_still_listed_beside_it(self):
        state, failing, _ = watch.plan({}, {"site-reach": "unreachable", "mac-disk": "low_disk"}, NOW)
        message = watch.words(state, failing, [], NOW, notes={"site-reach": "minimoi.ai"})
        self.assertIn("cannot reach minimoi.ai", message)
        self.assertIn("1 check(s) FAILED", message)
        self.assertIn("mac-disk: low_disk", message)
