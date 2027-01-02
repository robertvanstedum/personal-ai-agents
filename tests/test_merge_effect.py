"""The note on a pull request must say what the release will really do (INIT-2026-0029 block 1)."""

import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from scripts.ci import merge_effect as me
from scripts.ci.classify_release import ALL_SERVICES, classify

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/merge-note.yml"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def reading(effect, own=None, **extra):
    base = {"deploys": effect, "own": own or effect, "head": "a" * 40, "main": "b" * 40, "deployed_commit": "b" * 40,
            "deployed_note": "", "waiting_paths": 0, "read_at": "2026-12-10T12:00Z", "source": me.SOURCE}
    return {**base, **extra}


def test_a_document_only_change_builds_and_restarts_nothing():
    effect = me.merge_effect(["README.md", "docs/specs/spec_example.md"])
    assert (effect["release_class"], effect["services"], effect["companions"], effect["guildhall"]) == ("documents", [], [], False)
    note = me.render(reading(effect))
    assert "documents only: nothing is built and no service restarts" in note
    assert "Still reaches production" in note and "Rebuilt and restarted" not in note


def test_a_full_release_names_all_nine_what_goes_with_them_and_why():
    effect = me.merge_effect(["README.md", "unexpected/runtime_file.py"])
    assert effect["release_class"] == "full" and effect["services"] == list(ALL_SERVICES)
    assert effect["full_because"] == ["unexpected/runtime_file.py"]
    assert "assurance" not in effect["companions"]
    installed = me.merge_effect(["README.md", "unexpected/runtime_file.py"], assurance_installed=True)
    assert installed["companions"].count("assurance") == 1
    assert {"cos-board", "partnership-worker", "supervisor"} <= set(effect["companions"])
    assert effect["guildhall"]
    note = me.render(reading(effect))
    assert "full release, all 9 services are rebuilt and restarted" in note
    assert "**Why full:** `unexpected/runtime_file.py`" in note
    for service in ALL_SERVICES:
        assert service in note


def test_a_domain_release_names_only_its_services():
    effect = me.merge_effect(["domains/german/html_server.py"])
    assert (effect["release_class"], effect["services"], effect["companions"]) == ("domain", ["german", "system-bot"], [])
    assert me.merge_effect(["domains/german/html_server.py"], assurance_installed=True)["companions"] == ["assurance"]
    assert "2 of 9 services restart: german, system-bot" in me.render(reading(effect))


def test_a_release_that_leaves_the_release_notes_as_they_were_says_so():
    """Issue 1019: the partners said version 1.2 was in production long after 1.3, because nothing asked for the notes."""
    line = "**Release notes not changed**"
    assert line in me.render(reading(me.merge_effect(["minimoi_portal/app.py"])))
    assert line not in me.render(reading(me.merge_effect(["minimoi_portal/app.py", me.RELEASE_NOTES])))
    assert line not in me.render(reading(me.merge_effect(["README.md"])))
    assert (ROOT / me.RELEASE_NOTES).is_file()


def test_host_tools_and_guildhall_releases_restart_no_main_service():
    host = me.merge_effect(["scripts/jobs/watchdog.py"])
    assert not host["companions"]
    assert (host["release_class"], host["services"]) == ("host", [])
    assert "host tools only: nothing is built and no service restarts" in me.render(reading(host))
    guildhall = me.merge_effect(["scripts/operations/guildhall_prod.sh"])
    assert (guildhall["release_class"], guildhall["services"]) == ("guildhall", [])
    assert "Guildhall only: no main service restarts" in me.render(reading(guildhall))


def test_the_note_says_a_merge_does_not_release_master_craftsmans_image():
    effect = me.merge_effect(["docker/mc-agent-container/Dockerfile"])
    assert effect["release_class"] == "documents" and effect["mc_image_files"] == ["docker/mc-agent-container/Dockerfile"]
    assert "does **not** release it" in me.render(reading(effect))


def test_a_change_to_the_release_rules_is_called_out():
    effect = me.merge_effect(["scripts/ci/classify_release.py"])
    assert "edits the release rules" in me.render(reading(effect))


def test_the_notes_own_files_redeploy_nothing():
    assert classify(["scripts/ci/merge_effect.py", ".github/workflows/merge-note.yml",
                     "tests/test_merge_effect.py"]) == ("documents", ())


def test_every_container_the_release_script_recreates_beside_a_service_is_listed():
    script = (ROOT / "scripts/operations/deploy_scoped_release.sh").read_text()
    named = set(re.findall(r"up -d --no-deps ([a-z][a-z0-9-]*)", script))
    for group in re.findall(r"MINIMOI_1_2_COMPANIONS\+=\(([^)]*)\)", script):
        named.update(group.split())
    listed = {name for group in me.COMPANIONS.values() for name in group}
    listed.update(me.SHARED_COMPANIONS)
    assert named and named == listed


def test_the_last_deploy_is_found_by_the_rule_the_pipeline_uses():
    pipeline = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert "workflows/deploy.yml/runs?branch=main&event=push&status=success&per_page=20" in pipeline
    assert 'select(.name == "deploy")' in pipeline
    asked = []

    def fetch(url):
        asked.append(url)
        if "/workflows/" in url:
            return {"workflow_runs": [{"id": 2, "head_sha": "two"}, {"id": 1, "head_sha": "one"}]}
        skipped = url.endswith("/runs/2/jobs")                      # a documents-only run deploys nothing
        return {"jobs": [{"name": "deploy", "conclusion": "skipped" if skipped else "success"}]}

    assert me.last_deployed_commit("o/r", fetch) == "one"
    assert asked[0].endswith("workflows/deploy.yml/runs?branch=main&event=push&status=success&per_page=20")


@pytest.fixture
def repo(tmp_path):
    """main with a deployed commit, a later undeployed portal change, and a branch cut before it."""
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(path, text="x"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
        git("add", "-A")
        git("commit", "-qm", path)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    deployed = commit("README.md")
    git("branch", "change")
    commit("minimoi_portal/app.py")
    git("checkout", "-q", "change")
    commit("domains/german/app.py")
    git("checkout", "-q", "main")
    return tmp_path, deployed


def runs_for(sha):
    def fetch(url):
        if "/workflows/" in url:
            return {"workflow_runs": [{"id": 1, "head_sha": sha}]}
        return {"jobs": [{"name": "deploy", "conclusion": "success"}]}
    return fetch


def test_a_merge_also_deploys_what_is_on_main_and_not_yet_live(repo):
    root, deployed = repo
    result = me.merge_reading("change", "main", repository="o/r", root=root, fetch=runs_for(deployed), now=NOW)
    assert result["own"]["services"] == ["german", "system-bot"]          # a trial merge: main's portal change is not undone
    assert result["deploys"]["services"] == ["portal", "german", "system-bot"]
    assert result["waiting_paths"] == 1 and result["read_at"] == "2026-12-10T12:00Z"
    note = me.render(result)
    assert "Already on main, not yet recorded as deployed" in note and "This change alone: 2 of 9 services restart" in note


def test_reverting_a_change_that_is_still_deploying_is_not_documents_only(repo):
    root, deployed = repo

    def git(*args):
        return subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    compose = root / "docker-compose.prod.yml"
    compose.write_text("services:\n  curator:\n    image: one\n")
    git("add", "-A")
    git("commit", "-qm", "compose")
    deployed = git("rev-parse", "HEAD")
    compose.write_text("services:\n  curator:\n    image: two\n")
    (root / "minimoi_portal/app.py").write_text("changed")
    git("commit", "-qam", "waiting")
    git("checkout", "-qb", "revert")
    git("revert", "--no-edit", "HEAD")
    result = me.merge_reading("revert", "main", repository="o/r", root=root, fetch=runs_for(deployed), now=NOW)
    # Against the last deploy the two changes cancel out; if the waiting deploy finishes first, the revert restarts both.
    assert result["deploys"]["services"] == ["portal", "curator"] == result["own"]["services"]
    assert "2 of 9 services restart: portal, curator" in me.render(result)


def test_a_rerun_reads_main_as_it_is_now(tmp_path):
    def git(where, *args):
        return subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    def commit(where, name):
        (where / name).write_text(name)
        git(where, "add", "-A")
        git(where, "commit", "-qm", name)
        return git(where, "rev-parse", "HEAD")

    origin, runner = tmp_path / "origin", tmp_path / "runner"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    commit(origin, "start")
    git(origin, "checkout", "-qb", "change")
    head = commit(origin, "theirs")
    git(origin, "checkout", "-q", "main")
    subprocess.run(["git", "clone", "-q", str(origin), str(runner)], check=True)
    git(runner, "checkout", "-q", "--detach", "origin/main")
    git(runner, "merge", "-q", "--no-ff", "--no-edit", head)       # what the run was first given
    first = git(runner, "rev-parse", "HEAD")
    moved = commit(origin, "landed-since")

    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["merge-note"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "trial")
    output = tmp_path / "output"

    def run():
        git(runner, "checkout", "-q", "--detach", first)           # a re-run checks the same commit out again
        subprocess.run(["bash", "-e", "-c", script], cwd=runner, check=True, capture_output=True,
                       env={**os.environ, "GITHUB_OUTPUT": str(output)})

    run()
    assert git(runner, "rev-parse", "HEAD^1") == moved and git(runner, "rev-parse", "HEAD^2") == head
    assert not output.exists()
    git(origin, "merge", "-q", "--no-ff", "--no-edit", "change")    # once merged there is nothing to say
    run()
    assert output.read_text() == "on_main=true\n"


def test_an_unreadable_deploy_history_is_said_not_guessed(repo):
    root, _ = repo

    def broken(url):
        raise OSError("offline")

    result = me.merge_reading("change", "main", repository="o/r", root=root, fetch=broken, now=NOW)
    assert result["deployed_commit"] is None and result["deploys"] == result["own"]
    assert "Last deploy not established** (GitHub could not be read (OSError))" in me.render(result)


def test_the_workflow_runs_on_pull_requests_to_main_and_can_only_comment():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow[True]                                           # YAML reads the key "on" as a boolean
    assert list(triggers) == ["pull_request"] and triggers["pull_request"]["branches"] == ["main"]
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["merge-note"]
    assert job["permissions"] == {"contents": "read", "actions": "read", "pull-requests": "write"}
    text = WORKFLOW.read_text()
    assert "secrets." not in text and "pull_request_target" not in text
    assert me.MARKER in text
