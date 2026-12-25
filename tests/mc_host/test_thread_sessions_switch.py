"""The operator's switch to thread sessions and back (scripts/mc_host/thread_sessions.py), on a launch file in a temporary home with launchd stood in for."""
import json
import os
from pathlib import Path
import plistlib
import sys

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))
from scripts.mc_host import thread_sessions as S  # noqa: E402

LABEL, SID = "ai.minimoi.connection.test", "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def mac(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    calls = []
    monkeypatch.setattr(S, "launchctl", lambda *a: calls.append(a[0]) or 0)
    monkeypatch.setattr(S.time, "sleep", lambda s: None)
    root = tmp_path / "ledger"
    folder = root / "connection" / "claude-code"
    folder.mkdir(parents=True)
    (folder / "identity.json").write_text(json.dumps({"agent": "claude-code", "session_id": SID, "history": []}))
    plist, _ = S.places(LABEL)
    plist.parent.mkdir(parents=True)
    args = [sys.executable, "/old/scripts/agent_connection.py", "--root", str(root), "--agent", "claude-code", "--provider", "claude-stream", "--session-id", SID,
            "--claude-bin", "/x/claude", "--cwd", str(tmp_path), "--allowed-tools", "Read,Grep", "--max-budget-usd", "20", "run", "--start"]
    plist.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": args, "KeepAlive": True}))
    return plist, folder, calls


def session(folder):
    return json.loads((folder / "identity.json").read_text())["session_id"]


def test_without_apply_nothing_changes(mac):
    plist, folder, calls = mac
    before = plist.read_bytes()
    assert S.main(["on", "--label", LABEL, "--code", str(REPO)]) == 0
    assert plist.read_bytes() == before and session(folder) == SID and calls == []


def test_on_and_off_give_back_exactly_what_was_there(mac):
    plist, folder, calls = mac
    before = plist.read_bytes()
    page = folder / "anchor.md"
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--anchor-page", str(page), "--apply"]) == 2 and calls == []       # not there yet
    page.write_text("x")
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--anchor-page", str(page), "--apply"]) == 0
    args = plistlib.loads(plist.read_bytes())["ProgramArguments"]
    old = plistlib.loads(before)["ProgramArguments"]
    assert args == [old[0], str(REPO / "scripts/agent_connection.py"), *old[2:8], *old[10:-2], "--thread-sessions", "--anchor-page", str(page), "run", "--start"]
    assert session(folder) == "on-demand" and calls == ["bootout", "bootstrap"]
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--apply"]) == 2 and len(calls) == 2
    assert S.main(["off", "--label", LABEL, "--apply"]) == 0
    assert plist.read_bytes() == before and session(folder) == SID and calls == ["bootout", "bootstrap"] * 2
    assert S.main(["off", "--label", LABEL, "--apply"]) == 2


def test_work_is_switched_on_and_off_in_the_launch_file_only(mac, tmp_path):
    plist, folder, calls = mac
    root, listed = tmp_path / "work", tmp_path / "relayed.json"
    root.mkdir()
    values = ["--work-root", str(root), "--work-repo", str(REPO), "--work-base", "origin/main", "--work-requests", str(listed)]
    assert S.main(["work-on", "--label", LABEL, *values, "--apply"]) == 2                                      # thread sessions are not on
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--apply"]) == 0
    before = plistlib.loads(plist.read_bytes())
    assert S.main(["work-on", "--label", LABEL, *values, "--apply"]) == 2                                      # that sync has no list
    listed.write_text("[]")
    assert S.main(["work-on", "--label", LABEL, *values]) == 0 and plistlib.loads(plist.read_bytes()) == before
    assert S.main(["work-on", "--label", LABEL, *values, "--apply"]) == 0
    now = plistlib.loads(plist.read_bytes())
    assert now["EnvironmentVariables"]["MINIMOI_THREAD_WORK"] == "1" and now["ProgramArguments"] == [*before["ProgramArguments"][:-2], *values, "run", "--start"]
    assert S.main(["work-off", "--label", LABEL, "--apply"]) == 0
    assert plistlib.loads(plist.read_bytes()) == {**before, "EnvironmentVariables": {}} and calls[-2:] == ["bootout", "bootstrap"]


def test_a_switch_that_fails_puts_the_old_connection_back(mac, monkeypatch):
    plist, folder, calls = mac
    before, tries = plist.read_bytes(), []

    def refuse_first(*a):
        calls.append(a[0])
        tries.append(a) if a[0] == "bootstrap" else None
        return 1 if a[0] == "bootstrap" and len(tries) <= 4 else 0
    monkeypatch.setattr(S, "launchctl", refuse_first)
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--apply"]) == 2
    assert plist.read_bytes() == before and session(folder) == SID and calls[-1] == "bootstrap"


def test_another_jobs_launch_file_is_refused(mac):
    plist, _, calls = mac
    plist.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": ["/bin/sh", "/x/other.sh", "run", "--start"]}))
    assert S.main(["on", "--label", LABEL, "--code", str(REPO), "--apply"]) == 2 and calls == []
