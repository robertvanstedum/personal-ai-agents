#!/usr/bin/env python3
"""Keep one GitHub issue for the nightly full test suite.

A failed run opens the issue, or updates it when it is already open; it comments only when what fails has changed. A passing
run says so and closes it. The repository is public, so the issue holds test names and the run's link, never failure text.

  nightly_report.py --junit data/reports/junit.xml --result failure --suite failure --pdfs success --specs success \
    --sha <commit> --run-url <url>                  (GITHUB_REPOSITORY and GITHUB_TOKEN from the environment)
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET

TITLE = "Nightly full test suite is failing"
MARK = "<!-- nightly-tests -->"
LABEL = "testing"                  # an existing label; the list below is filtered by it
BOT = "github-actions[bot]"
MAX_LISTED = 100
CHECKS = {"suite": "The test suite", "pdfs": "The README, ARCHITECTURE and ROADMAP PDF check", "specs": "The spec naming check"}


def failed_tests(junit: Path) -> list[str] | None:
    """Sorted names of the tests that failed, or None when the run left no readable report."""
    try:
        cases = list(ET.parse(junit).getroot().iter("testcase"))
    except (OSError, ET.ParseError):
        return None
    if not cases:
        return None
    return sorted({".".join(filter(None, (c.get("classname"), c.get("name") or "unknown"))) for c in cases
                   if c.find("failure") is not None or c.find("error") is not None})


def problems(tests: list[str] | None, outcomes: dict[str, str]) -> list[str]:
    """What is wrong, one line each and stable between runs, so two nights can be compared."""
    # One line of plain characters each: a parametrised test's name can hold anything.
    out = ["`" + re.sub(r"[`\s]+", " ", t)[:300] + "`" for t in tests or []]
    for key, name in CHECKS.items():
        if outcomes.get(key) == "success" or (key == "suite" and tests and outcomes.get(key) == "failure"):
            continue
        out.append(f"{name} did not finish" if key == "suite" else f"{name} did not pass")
    return out or ["The run failed before or after the checks"]


def body(found: list[str], sha: str, run_url: str) -> str:
    listed = "\n".join("- " + line for line in found[:MAX_LISTED])
    more = f"\n- and {len(found) - MAX_LISTED} more" if len(found) > MAX_LISTED else ""
    return (f"{MARK}\nThe latest nightly run on `main` failed at {sha[:8]}: {run_url}\n\n{listed}{more}\n\n"
            "This issue is updated by each nightly run and closes itself when one passes.")


def listed(text: str) -> list[str]:
    return [line for line in (text or "").replace("\r\n", "\n").split("\n") if line.startswith("- ")]


def github(method: str, path: str, data: dict | None = None):
    request = urllib.request.Request(
        f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}", method=method,
        data=None if data is None else json.dumps(data).encode(),
        headers={"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:        # noqa: S310 - fixed https host
        return json.load(response)


def report(result: str, tests: list[str] | None, outcomes: dict[str, str], sha: str, run_url: str, api=github) -> str:
    issues = api("GET", f"issues?state=open&labels={LABEL}&per_page=100")
    # Only the workflow's own issue: anyone may open one on a public repository and copy the mark.
    mine = next((i for i in issues if MARK in (i.get("body") or "") and (i.get("user") or {}).get("login") == BOT
                 and "pull_request" not in i), None)
    if result == "success":
        if mine is None:
            return "passed; no open issue"
        api("POST", f"issues/{mine['number']}/comments", {"body": f"The nightly run passed at {sha[:8]}: {run_url}"})
        api("PATCH", f"issues/{mine['number']}", {"state": "closed"})
        return f"passed; closed issue {mine['number']}"
    text = body(problems(tests, outcomes), sha, run_url)
    if mine is None:
        made = api("POST", "issues", {"title": TITLE, "body": text, "labels": [LABEL]})
        return f"failed; opened issue {made['number']}"
    api("PATCH", f"issues/{mine['number']}", {"body": text})
    if listed(mine["body"]) == listed(text):
        return f"failed as before; updated issue {mine['number']}"
    api("POST", f"issues/{mine['number']}/comments", {"body": f"What fails has changed; the list above is current. {run_url}"})
    return f"failed differently; updated issue {mine['number']}"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--junit", type=Path, required=True)
    p.add_argument("--result", required=True)
    for key in CHECKS:
        p.add_argument("--" + key, default="")
    p.add_argument("--sha", required=True)
    p.add_argument("--run-url", required=True)
    a = p.parse_args(argv)
    print(report(a.result, failed_tests(a.junit), {k: getattr(a, k) for k in CHECKS}, a.sha, a.run_url))
    return 0


if __name__ == "__main__":
    sys.exit(main())
