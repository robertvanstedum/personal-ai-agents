"""A release that changes only host scripts still runs the deploy job, so the host-script install puts them in place.

Before: a diff of only scripts/jobs/* (shipped to /opt/minimoi/jobs-tools by the deploy job) classified as
'documents', which skips build-push and therefore the deploy job; the files reached the hosts only with the next
real deploy (#716 review, 28 Nov 2026)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scripts.ci import classify_release as cr
from scripts.ci import select_tests

REPO = Path(__file__).resolve().parents[2]
DEPLOY = (REPO / ".github/workflows/deploy.yml").read_text()
SHIPPED = cr.shipped_host_scripts()
NO_STACKS = {"guildhall": False}


def _class(paths: list[str]) -> str:
    release_class, services = cr.classify(paths)
    return cr.release_class_with_stacks(release_class, cr.guildhall(paths, services), paths)


def test_the_shipped_list_is_read_from_config():
    assert "scripts/jobs/host_watchdog.sh" in SHIPPED and "scripts/jobs/watchdog.py" in SHIPPED
    entries = json.loads((REPO / "config/host_scripts.json").read_text())["entries"]
    assert SHIPPED == {e["repo"] for e in entries if e.get("ship")}


@pytest.mark.parametrize("paths", [
    ["scripts/jobs/host_watchdog.sh"],
    ["scripts/jobs/watchdog.py"],
    ["scripts/jobs/daily_health.py", "scripts/jobs/install_host_watchdog.sh"],
    ["scripts/jobs/watchdog.py", "docs/runbooks/x.md", "tests/jobs/test_watchdog.py"],
])
def test_a_host_script_only_diff_is_a_host_release(paths):
    assert _class(paths) == "host"


def test_every_shipped_host_script_alone_reaches_the_hosts():
    for path in sorted(SHIPPED):
        assert _class([path]) != "documents", path


@pytest.mark.parametrize("paths", [["docs/README.md"], ["tests/jobs/test_health.py"], ["planning-studio/x.md"]])
def test_documents_stay_documents(paths):
    assert _class(paths) == "documents"


def test_guildhall_keeps_its_precedence_and_real_classes_are_untouched():
    assert cr.release_class_with_stacks("documents", {"guildhall": True}, ["scripts/jobs/watchdog.py"]) == "guildhall"
    assert cr.release_class_with_stacks("domain", NO_STACKS, ["scripts/jobs/watchdog.py"]) == "domain"
    assert cr.release_class_with_stacks("documents", NO_STACKS, ["docs/x.md"], frozenset()) == "documents"


def test_wave0b_diff_deploys():
    """#716: its own diff already classifies full (backup scripts, parity tool and host_scripts.json are unowned)."""
    paths = ["config/host_scripts.json", "core/jobs/alert.py", "core/jobs/deadman.py", "scripts/backup_local.sh",
             "scripts/backup_s3.sh", "scripts/jobs/daily_health.py", "scripts/jobs/host_watchdog.sh",
             "scripts/jobs/install_host_watchdog.sh", "scripts/jobs/watchdog.py",
             "scripts/operations/host_script_parity.py", "tests/jobs/test_deadman.py"]
    assert _class(paths) == "full"


def test_the_cli_reports_host_from_stdin(tmp_path):
    import subprocess
    import sys
    done = subprocess.run([sys.executable, str(REPO / "scripts/ci/classify_release.py")], input="scripts/jobs/watchdog.py\n",
                          capture_output=True, text=True, cwd=REPO)
    assert json.loads(done.stdout)["release_class"] == "host"


def test_the_deploy_workflow_runs_the_host_install_for_a_host_release():
    """build-push runs for anything but documents; the deploy job needs it; the install step has no guard; only the
    docs job is documents-only. So a 'host' release installs host scripts and restarts nothing."""
    assert "needs.classify.outputs.release_class != 'documents'" in DEPLOY.split("  build-push:", 1)[1].split("\n  build-worker:", 1)[0]
    deploy = DEPLOY.split("\n  deploy:\n", 1)[1].split("\n  deploy-docs:", 1)[0]
    assert "needs.build-push.result == 'success'" in deploy
    install = deploy.split("- name: Install host scripts and check parity on EC2", 1)[1].split("\n      - name:", 1)[0]
    assert not re.search(r"^\s+if:", install, re.M)
    restart = deploy.split("- name: Deploy on EC2", 1)[1].split("\n      - name:", 1)[0]
    assert "if: needs.classify.outputs.services != ''" in restart
    assert "release_class == 'documents'" in DEPLOY.split("\n  deploy-docs:", 1)[1].split("\n  notify:", 1)[0]


def test_test_selection_for_a_host_release_runs_the_changed_tools_tests_and_the_release_guards():
    result = select_tests.select(["scripts/jobs/watchdog.py"], "host", "push")
    assert result["test_scope"] in ("focused", "full")
    targets = set(result["test_targets"])
    if result["test_scope"] == "full":
        assert "tests/" in targets
    else:
        assert {"tests/jobs/test_watchdog.py", "tests/ci/test_host_script_release.py",
                "tests/test_release_classifier.py", "tests/test_immutable_production_deploy.py"} <= targets


@pytest.mark.parametrize("path,expected", [
    ("scripts/jobs/not_yet_listed.py", {"host"}),
    ("core/jobs/not_yet_listed.py", {"host", "domain", "full"}),   # shared code may already deploy as a service change
])
def test_an_unlisted_file_under_a_host_prefix_still_deploys(path, expected):
    """Deliberately conservative: a new tool under scripts/jobs/ or core/jobs/ deploys even before it is listed in
    config/host_scripts.json. A needless deploy is cheaper than a silently skipped one. Never 'documents'."""
    assert path not in SHIPPED
    assert _class([path]) in expected
