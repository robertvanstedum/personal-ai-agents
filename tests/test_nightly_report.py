"""scripts/ci/nightly_report.py: one issue for the nightly run, opened, updated and closed. No network.

Until 7 Dec 2026 the run had no permission to file issues, so 24 failed nights in a row reached nobody."""
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("nightly_report", ROOT / "scripts/ci/nightly_report.py")
nr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nr)

OK = {"suite": "success", "pdfs": "success", "specs": "success"}
RED = {**OK, "suite": "failure"}


class GitHub:
    def __init__(self, *issues):
        self.issues, self.comments = list(issues), []

    def __call__(self, method, path, data=None):
        if method == "GET":
            return [dict(i) for i in self.issues if i["state"] == "open"]
        if path == "issues":
            self.issues.append({"number": 900 + len(self.issues), "state": "open", "user": {"login": nr.BOT}, **data})
            return self.issues[-1]
        number = int(path.split("/")[1])
        issue = next(i for i in self.issues if i["number"] == number)
        if path.endswith("/comments"):
            self.comments.append((number, data["body"]))
        else:
            issue.update(data)
        return issue


def night(gh, result, tests, outcomes=RED, sha="a" * 40):
    return nr.report(result, tests, outcomes, sha, "https://example.test/run", api=gh)


def test_one_issue_is_opened_updated_and_closed():
    gh = GitHub()
    night(gh, "failure", ["tests.a.test_one"])
    (issue,) = gh.issues
    assert issue["title"] == nr.TITLE and "`tests.a.test_one`" in issue["body"] and gh.comments == []
    night(gh, "failure", ["tests.a.test_one"], sha="b" * 40)                  # the same failure: current, and no new message
    assert len(gh.issues) == 1 and "bbbbbbbb" in gh.issues[0]["body"] and gh.comments == []
    night(gh, "failure", ["tests.a.test_one", "tests.b.test_two"])            # a new failure is said
    assert len(gh.issues) == 1 and "`tests.b.test_two`" in gh.issues[0]["body"] and len(gh.comments) == 1
    night(gh, "success", [], OK)
    assert gh.issues[0]["state"] == "closed" and "passed" in gh.comments[-1][1]
    night(gh, "success", [], OK)
    assert len(gh.issues) == 1 and len(gh.comments) == 2
    night(gh, "failure", ["tests.a.test_one"])                                # later trouble opens a new one
    assert [i["state"] for i in gh.issues] == ["closed", "open"]


def test_only_the_workflows_own_issue_is_touched():
    theirs = {"number": 7, "state": "open", "user": {"login": "someone"}, "title": nr.TITLE, "body": nr.MARK}
    other = {"number": 8, "state": "open", "user": {"login": nr.BOT}, "title": "Another", "body": None}
    gh = GitHub(dict(theirs), dict(other))
    night(gh, "failure", ["tests.a.test_one"])
    night(gh, "success", [], OK)
    assert gh.issues[:2] == [theirs, other] and gh.issues[2]["state"] == "closed"


def test_a_run_that_never_reached_the_tests_says_so(tmp_path):
    assert nr.failed_tests(tmp_path / "missing.xml") is None
    gh = GitHub()
    night(gh, "failure", None, {"suite": "skipped", "pdfs": "failure", "specs": "success"})
    assert nr.listed(gh.issues[0]["body"]) == ["- The test suite did not finish",
                                              "- The README, ARCHITECTURE and ROADMAP PDF check did not pass"]
    # Cancelled or out of time part way: the list is not presented as complete.
    assert nr.problems(["tests.a.test_one"], {**OK, "suite": "cancelled"}) == ["`tests.a.test_one`", "The test suite did not finish"]
    assert nr.problems(["tests.a.test_one"], RED) == ["`tests.a.test_one`"]
    assert nr.problems([], OK) == ["The run failed before or after the checks"]


def test_the_issue_names_tests_and_never_carries_failure_text(tmp_path):
    junit = tmp_path / "junit.xml"
    junit.write_text('<testsuites><testsuite><testcase classname="tests.a" name="test_ok"/>'
                     '<testcase classname="tests.a" name="test_bad[x`&#10;- y]"><failure message="private text">private text</failure></testcase>'
                     '<testcase classname="" name="tests.b"><error message="private text"/></testcase></testsuite></testsuites>')
    names = nr.failed_tests(junit)
    assert len(names) == 2
    text = nr.body(nr.problems(names, RED), "c" * 40, "https://example.test/run")
    assert nr.listed(text) == ["- `tests.a.test_bad[x - y]`", "- `tests.b`"] and "private text" not in text
    many = nr.body([str(n) for n in range(150)], "c" * 40, "u")
    assert len(nr.listed(many)) == nr.MAX_LISTED + 1 and "and 50 more" in many


@pytest.mark.parametrize("text", ["", "not xml", "<testsuites/>"])
def test_an_unreadable_report_is_not_a_clean_one(tmp_path, text):
    (tmp_path / "junit.xml").write_text(text)
    assert nr.failed_tests(tmp_path / "junit.xml") is None


def test_the_workflow_may_write_issues_and_nothing_stops_the_suite_or_the_report():
    workflow = yaml.safe_load((ROOT / ".github/workflows/nightly-tests.yml").read_text())
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    steps = workflow["jobs"]["test"]["steps"]
    at = {s.get("id"): n for n, s in enumerate(steps) if s.get("id")}
    assert at["suite"] < at["pdfs"] and at["suite"] < at["specs"]
    assert steps[at["pdfs"]]["if"] == steps[at["specs"]]["if"] == "always()"
    last = steps[-1]
    assert "nightly_report.py" in last["run"] and last["if"] == "always() && github.ref == 'refs/heads/main' && github.run_attempt == 1"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert steps[0]["with"]["persist-credentials"] is False
