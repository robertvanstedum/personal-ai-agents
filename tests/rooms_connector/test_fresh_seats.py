"""The fresh meeting seats' install script: what it writes, what it refuses, and that it changes nothing without --apply."""
import json
import plistlib
from pathlib import Path

import pytest

from scripts.rooms import fresh_seats as fs
from services.rooms_connector.claude_runner import startup_problems


def rooms_root(tmp: Path) -> Path:
    root = tmp / "rooms"
    for agent in fs.AGENTS:
        (root / "secrets" / agent).mkdir(parents=True)
        work = "rooms-connector-codex.token" if agent == "codex" else "rooms-connector-mac.token"
        for name in (f"{agent}.token", work):
            (root / "secrets" / agent / name).write_text("x")
    (root / "config.json").write_text(json.dumps({"python": "/usr/bin/python3", "jobs_root": str(tmp / "jobs")}))
    (root / "watchdog-config").mkdir()
    (root / "watchdog-config/scheduled_jobs.json").write_text(json.dumps({"jobs": [{"id": "other"}]}))
    return root


def prepared(tmp: Path) -> Path:
    root = rooms_root(tmp)
    app = tmp / "CodexCLI.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / fs.CODEX_BUNDLE_BINARY).write_text("codex program")
    claude = tmp / "claude"
    claude.write_text("claude program")
    assert fs.prepare(root, fs.REPO, None, str(claude), app, apply=True) == 0
    return root


def test_prepare_without_apply_changes_nothing(tmp_path):
    root = rooms_root(tmp_path)
    app = tmp_path / "CodexCLI.app"
    (app / "Contents/MacOS").mkdir(parents=True)
    (app / fs.CODEX_BUNDLE_BINARY).write_text("p")
    claude = tmp_path / "claude"
    claude.write_text("c")
    assert fs.prepare(root, fs.REPO, None, str(claude), app, apply=False) == 0
    assert not fs.fresh(root).exists()


def test_prepare_keeps_its_own_copy_of_the_codex_program_and_pins_both(tmp_path):
    root = prepared(tmp_path)
    config = fs.load(root)
    codex = Path(config["programs"]["codex"]["binary"])
    assert fs.fresh(root) in codex.parents and codex.read_text() == "codex program"
    assert config["programs"]["codex"]["sha256"] == fs.sha256_file(codex)
    assert config["programs"]["claude-code"]["sha256"] == fs.sha256_file(tmp_path / "claude")
    assert (fs.fresh(root) / "config.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(fs.Stop):                      # a second prepare never overwrites the pins
        fs.prepare(root, fs.REPO, None, str(tmp_path / "claude"), tmp_path / "CodexCLI.app", apply=True)


def test_a_seat_has_no_managed_ledger_and_its_own_state(tmp_path):
    root = prepared(tmp_path)
    config = fs.load(root)
    docs = fs.launch_files(root, config)
    assert set(docs) == {fs.label("claude-code"), fs.label("codex"), fs.MONITOR}
    for agent in fs.AGENTS:
        env = docs[fs.label(agent)]["EnvironmentVariables"]
        assert "ROOMS_MANAGED_LEDGER" not in env                      # the managed runner is the standing session
        assert env["ROOMS_RECORDS_PROFILE"] == "production" and env["ROOMS_RECORDS_PRODUCTION"] == "1"
        assert env["ROOMS_CONNECTOR_STATE"] == str(fs.fresh(root) / "state" / agent)
        assert env["ROOMS_CONNECTOR_SECRETS"] != env["ROOMS_CONNECTOR_STATE"]
        plistlib.dumps(docs[fs.label(agent)])
    codex = docs[fs.label("codex")]["EnvironmentVariables"]
    assert codex["CODEX_HOME"] == str(fs.fresh(root) / "codex-home") and codex["CODEX_CLI"].startswith(str(fs.fresh(root)))


def test_the_connector_admits_a_seats_environment(tmp_path):
    from services.rooms_worker.transport_profile import admit_runtime
    root = prepared(tmp_path)
    for agent in fs.AGENTS:
        url, profile = admit_runtime(fs.environment(root, fs.load(root), agent), kind="connector")
        assert (url, profile) == (fs.RECORDS_URL, "production")


def test_a_changed_program_or_a_missing_credential_is_named(tmp_path, monkeypatch):
    root = prepared(tmp_path)
    config = fs.load(root)
    (root / "secrets/codex/codex.token").unlink()
    assert fs.seat_reason(root, config, "codex") == "records_credential_missing"
    (tmp_path / "claude").write_text("another program")
    assert fs.seat_reason(root, config, "claude-code") == "program_changed_since_prepare"


def test_install_refuses_a_seat_that_is_signed_out_and_starts_nothing(tmp_path, monkeypatch):
    root = prepared(tmp_path)
    started = []
    monkeypatch.setattr(fs, "LAUNCH_DIR", tmp_path / "LaunchAgents")
    monkeypatch.setattr(fs, "launchctl", lambda *a: started.append(a))
    monkeypatch.setattr(fs, "seat_reason", lambda r, c, agent: "signed_out" if agent == "codex" else None)
    with pytest.raises(fs.Stop):
        fs.install(root, apply=True)
    assert started == [] and not (tmp_path / "LaunchAgents").exists()


def test_install_and_remove_start_stop_and_keep_the_watchdog_list_in_step(tmp_path, monkeypatch):
    root = prepared(tmp_path)
    launch = tmp_path / "LaunchAgents"
    launch.mkdir()
    calls = []

    class Done:
        returncode, stdout = 0, ""

    monkeypatch.setattr(fs, "LAUNCH_DIR", launch)
    monkeypatch.setattr(fs, "launchctl", lambda *a: calls.append(a) or Done())
    monkeypatch.setattr(fs, "seat_reason", lambda r, c, agent: "not_proven_with_this_runner")     # installable: the proof needs a running seat
    registry = root / fs.REGISTRY

    assert fs.install(root, apply=False) == 0
    assert calls == [] and list(launch.iterdir()) == [] and json.loads(registry.read_text()) == {"jobs": [{"id": "other"}]}

    assert fs.install(root, apply=True) == 0
    assert sorted(p.name for p in launch.iterdir()) == sorted(f"{n}.plist" for n in (fs.label("claude-code"), fs.label("codex"), fs.MONITOR))
    assert [c[0] for c in calls] == ["bootstrap"] * 3
    assert {j["id"] for j in json.loads(registry.read_text())["jobs"]} == {"other", *fs.JOB_IDS.values()}
    with pytest.raises(fs.Stop):                      # a second install never overwrites a launch file
        fs.install(root, apply=True)

    assert fs.remove(root, apply=True) == 0
    assert list(launch.iterdir()) == []
    assert json.loads(registry.read_text()) == {"jobs": [{"id": "other"}]}
    assert len(list(fs.fresh(root).glob("removed-*/*.plist"))) == 3          # set aside, not deleted


def test_the_retention_setting_alone_does_not_stop_a_claude_code_seat(tmp_path):
    home, cwd = tmp_path / "home", tmp_path / "turn"
    (home / ".claude").mkdir(parents=True)
    cwd.mkdir()
    (home / ".claude/settings.json").write_text(json.dumps({"cleanupPeriodDays": 365, "theme": "dark"}))
    assert startup_problems(home, cwd) == []
    (home / ".claude/settings.json").write_text(json.dumps({"cleanupPeriodDays": 365, "permissions": {}}))
    assert startup_problems(home, cwd) == ["settings.json keys: permissions"]
