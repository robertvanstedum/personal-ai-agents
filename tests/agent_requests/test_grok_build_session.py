"""Grok Build handoff session: fake program only. No paid turn."""
from pathlib import Path
import os
import stat
import time

from core.agent_requests.grok_build_session import GrokBuildSessionProvider, runtime_refusal


def fake_cli(tmp_path, body="exit 0"):
    path = tmp_path / "grok-build-handoff"
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


def test_editor_launcher_and_work_thread_cli_are_refused():
    assert runtime_refusal("/usr/local/bin/grok-build") == "editor_launcher"
    assert runtime_refusal(str(Path.home() / ".grok" / "bin" / "grok")) == "work_thread_cli"
    assert runtime_refusal("/tmp/grok_responder.py") == "work_thread_responder"


def test_notice_starts_a_headless_turn_not_a_standing_tui(tmp_path):
    log = tmp_path / "argv.txt"
    cli = fake_cli(tmp_path, f'printf "%s\\n" "$@" > "{log}"; sleep 0.2')
    provider = GrokBuildSessionProvider(cli, str(tmp_path), str(tmp_path / "ledger"), "sess", binary_sha256="ab")
    (tmp_path / "ledger").mkdir()
    provider.start()
    assert provider.probe().state == "idle"
    got = provider.deliver("REQUEST r-test", "r-test")
    assert got.status == "accepted"
    assert provider.probe().state == "busy"
    deadline = time.time() + 3
    while provider.probe().state == "busy" and time.time() < deadline:
        time.sleep(0.05)
    assert provider.probe().state == "idle"
    argv = log.read_text().splitlines()
    assert "-p" in argv
    assert "REQUEST r-test" in argv
    assert "--output-format" in argv
    assert "--add-dir" not in argv
    provider.close()


def test_standing_stream_json_flags_are_not_used(tmp_path):
    cli = fake_cli(tmp_path)
    provider = GrokBuildSessionProvider(cli, str(tmp_path), str(tmp_path), "sess")
    argv = provider.argv("hello")
    assert argv[1] == "-p"
    assert "--session-id" not in argv
    assert "stream-json" not in argv
