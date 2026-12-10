"""Three builders (docs/specs/three_builders_2026-12-09.md): Codex builds, Grok fenced by grok_fence.py."""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from core.mc_delegation_runner import builder_pytest as B
from core.mc_delegation_runner import commands, cost, dispatcher_adapter, envelope, grok_fence

PY = "/Users/someone/project/venv/bin/python"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
needs_sandbox = pytest.mark.skipif(not os.path.exists(SANDBOX_EXEC), reason="macOS sandbox-exec")


def grok_part(argv):
    return argv[argv.index("--") + 1:]


def test_all_three_builders_are_offered_and_bound():
    assert set(envelope.ACTORS) == {"claude-code", "codex", "grok"}
    assert set(cost.ENFORCERS) == {"claude-code", "codex", "grok"}


def test_a_grok_build_starts_inside_the_fence_with_the_owner_s_tools_closed(tmp_path):
    c = commands.argv("grok", "build", "do it", tmp_path, test_python=PY)
    assert c[:3] == [sys.executable, "-I", commands.GROK_FENCE]
    assert c[c.index("--checkout") + 1] == str(tmp_path) and c[c.index("--tmp") + 1] == str(commands.builder_tmp(tmp_path))
    assert commands.builder_tmp(tmp_path).is_dir() and tmp_path not in commands.builder_tmp(tmp_path).parents
    g = grok_part(c)
    assert g[0] == commands.GROK_BINARY and g[1] == "-p" and "--no-memory" in g and "--disable-web-search" in g
    assert g[g.index("--permission-mode") + 1] == "bypassPermissions"
    assert "run_terminal_cmd" in g[g.index("--tools") + 1]
    assert {"search_tool", "use_tool", "web_search", "web_fetch", "CallMcpTool"} <= set(g[g.index("--disallowed-tools") + 1].split(","))
    denied = [g[i + 1] for i, a in enumerate(g) if a == "--deny"]
    assert {"Bash(pip*)", "Bash(git push*)", "Bash(curl*)"} <= set(denied)
    prompt = g[2]
    assert f"{PY} -I -B {commands.BUILDER_PYTEST}" in prompt and "only inside the sandbox" in prompt
    argv, env = cost.ENFORCERS["grok"].apply(c, {"PATH": "/usr/bin"}, 5.0)
    assert argv == c and env == {"PATH": "/usr/bin"}


def test_grok_research_reads_only(tmp_path):
    g = grok_part(commands.argv("grok", "research", "look", tmp_path))
    assert g[g.index("--tools") + 1] == "read_file,list_dir,grep" and "--deny" not in g
    assert g[g.index("--max-turns") + 1] == "30"


@pytest.mark.parametrize("change", [
    lambda c: c[3:],                                                         # not through the fence
    lambda c: [*c, "--trust"],
    lambda c: [*c[:c.index("--disallowed-tools")], *c[c.index("--disallowed-tools") + 2:]],
    lambda c: [x if x != "--max-turns" else "--other" for x in c],
    lambda c: [x.replace("search_tool,", "") if "search_tool" in x else x for x in c],
    # cross review, 10 Dec: spellings and options a denylist would miss
    lambda c: [*c, "--trust=yes"],
    lambda c: [*c[:3], "--grok-home", "/", *c[3:]],
    lambda c: [*c[:4], "/", *c[5:]],                                          # --tmp no longer under the checkout
    lambda c: [*c, "--disallowed-tools", "nothing"],                         # a second list
    lambda c: [x if x != "bypassPermissions" else "default" for x in c],
    lambda c: [x if x != "Bash(pip*)" else "Bash(nothing*)" for x in c],      # a deny rule dropped
    lambda c: [*c, "--mcp-config", "x.json"],
    lambda c: [*c[:8], "/usr/bin/env", *c[9:]],                               # not Grok
])
def test_the_grok_limit_refuses_anything_unfenced_or_open(tmp_path, change):
    c = commands.argv("grok", "build", "x", tmp_path, test_python=PY)
    with pytest.raises(ValueError):
        cost.ENFORCERS["grok"].apply(change(c), {}, 5.0)


def test_a_codex_build_is_built_but_held_and_research_keeps_its_exact_shape(tmp_path):
    """Cross review, 10 Dec: Codex's own sandbox reads the secret folders, so the runner refuses a Codex build."""
    c = commands.argv("codex", "build", "do it", tmp_path, test_python=PY)
    assert c[c.index("--sandbox") + 1] == "workspace-write"
    assert f"{PY} -I -B {commands.BUILDER_PYTEST}" in c[-1] and "only inside the sandbox" in c[-1]
    with pytest.raises(ValueError):
        cost.ENFORCERS["codex"].apply(c, {}, 5.0)
    r = commands.argv("codex", "research", "look", tmp_path)
    assert cost.ENFORCERS["codex"].apply(r, {}, 5.0)[0] == r
    for bad in ([*r[:-1], "-c", "sandbox_workspace_write.network_access=true", r[-1]],
                [*r[:-1], "--dangerously-bypass-approvals-and-sandbox", r[-1]], [*r[:-1], "--add-dir=/", r[-1]]):
        with pytest.raises(ValueError):
            cost.ENFORCERS["codex"].apply(bad, {}, 5.0)


def test_the_temporary_folder_is_outside_the_checkout_and_starts_empty(tmp_path):
    task = tmp_path / "work" / "job-1"
    task.mkdir(parents=True)
    old = commands.fresh_builder_tmp(tmp_path / "work" / "job-0")
    (old / "left.txt").write_text("from an earlier job")
    tmp = commands.fresh_builder_tmp(task)
    assert tmp == tmp_path / "work-builder-tmp" / "job-1" and list(tmp.iterdir()) == [] and not old.exists()
    assert list((tmp_path / "work").iterdir()) == [task]          # the work folder holds only the job (installers' idle check)


def test_a_grok_build_needs_the_test_command_and_a_held_codex_build_gets_no_shell_words(tmp_path):
    with pytest.raises(ValueError):
        commands.argv("grok", "build", "x", tmp_path)
    c = commands.argv("codex", "build", "x", tmp_path)             # refused by CodexPlanLimit in any case
    assert "only inside the sandbox" not in c[-1] and "no other shell command" not in c[-1]
    with pytest.raises(ValueError):
        cost.ENFORCERS["codex"].apply(c, {}, None)


def test_grok_answers_are_read_and_named():
    ok = {"type": "result", "subtype": "success", "is_error": False, "result": "Done: 3 passed.", "sessionId": "s"}
    assert dispatcher_adapter.readable(json.dumps(ok).encode()) == "Done: 3 passed."
    bad = {**ok, "is_error": True, "subtype": "error", "result": "half way"}
    assert dispatcher_adapter.readable(json.dumps(bad).encode()) == "Grok reported an error: half way"
    err = {"type": "error", "message": "The model did not answer within 300s."}
    assert dispatcher_adapter.readable(json.dumps(err).encode()) == "Grok stopped with an error: The model did not answer within 300s."
    claude = {"type": "result", "is_error": True, "result": "x"}
    assert dispatcher_adapter.readable(json.dumps(claude).encode()) == "Claude Code reported an error: x"


@pytest.mark.parametrize("marker", [{"MINIMOI_GROK_FENCE": "1"}, {"CODEX_SANDBOX": "seatbelt"}, {"SANDBOX_RUNTIME": "1"}])
def test_each_builder_s_sandbox_marker_counts_only_with_a_refusal(tmp_path, monkeypatch, marker):
    (tmp_path / "co" / ".git").mkdir(parents=True)
    for k, v in marker.items():
        monkeypatch.setenv(k, v)
    assert B.confined(tmp_path / "co") is False                     # the marker, but nothing holds the write
    monkeypatch.setattr(B.os, "open", lambda *a: (_ for _ in ()).throw(PermissionError(1, "Operation not permitted")))
    assert B.confined(tmp_path / "co") is True


def test_the_gate_lets_through_only_grok_s_model_routes():
    gate = grok_fence.Gate(log=None)
    try:
        assert gate.allowed("cli-chat-proxy.grok.com:443") and gate.allowed("API.X.AI:443")
        for t in ("example.com:443", "api.x.ai:80", "pypi.org:443", "api.x.ai.evil.com:443", "x.ai:443", ""):
            assert not gate.allowed(t)
        with socket.create_connection(("127.0.0.1", gate.port), timeout=5) as s:
            s.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com\r\n\r\n")
            assert s.recv(100).startswith(b"HTTP/1.1 403")
        with socket.create_connection(("127.0.0.1", gate.port), timeout=5) as s:
            s.sendall(b"GET http://api.x.ai/ HTTP/1.1\r\nHost: api.x.ai\r\n\r\n")      # plain HTTP: never
            assert s.recv(100).startswith(b"HTTP/1.1 403")
        assert ("example.com:443", False) in gate.asked
    finally:
        gate.close()


@needs_sandbox
def test_inside_the_fence_a_command_writes_only_in_the_checkout_and_reaches_only_the_gate(tmp_path):
    co, tmp, home = tmp_path / "co", tmp_path / "tmp", tmp_path / "grok-home"
    for d in (co / ".git", home):
        d.mkdir(parents=True)
    other = socket.socket()
    other.bind(("127.0.0.1", 0))
    other.listen(1)
    port = other.getsockname()[1]
    script = (
        "import os, socket\n"
        f"try:\n    open({str(tmp_path / 'outside.txt')!r}, 'w').write('x'); print('outside: written')\n"
        "except OSError as e:\n    print('outside:', e.errno)\n"
        "open('inside.txt', 'w').write('x'); print('inside: written')\n"
        f"try:\n    socket.create_connection(('127.0.0.1', {port}), timeout=3); print('other port: open')\n"
        "except OSError as e:\n    print('other port:', e.errno)\n"
        "gate = int(os.environ['HTTPS_PROXY'].rsplit(':', 1)[1])\n"
        "s = socket.create_connection(('127.0.0.1', gate), timeout=3)\n"
        "s.sendall(b'CONNECT example.com:443 HTTP/1.1\\r\\n\\r\\n'); print('gate:', s.recv(12).decode())\n"
        "print('marker:', os.environ.get('MINIMOI_GROK_FENCE'), 'key:', os.environ.get('XAI_API_KEY'))\n")
    env = {**os.environ, "XAI_API_KEY": "should-not-pass"}
    out = subprocess.run([sys.executable, "-I", commands.GROK_FENCE, "--checkout", str(co), "--tmp", str(tmp),
                          "--grok-home", str(home), "--", sys.executable, "-I", "-c", script],
                         capture_output=True, text=True, timeout=60, env=env)
    other.close()
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert "outside: 1" in lines and not (tmp_path / "outside.txt").exists()
    assert "inside: written" in lines and (co / "inside.txt").exists()
    assert "other port: 1" in lines
    assert "gate: HTTP/1.1 403" in lines and "grok_fence: gate refused example.com:443" in out.stderr
    assert "marker: 1 key: None" in lines


def test_the_fence_refuses_to_run_without_sandbox_exec(tmp_path, monkeypatch):
    monkeypatch.setattr(grok_fence, "SANDBOX_EXEC", str(tmp_path / "missing"))
    assert grok_fence.main(["--checkout", str(tmp_path), "--tmp", str(tmp_path / "t"), "--", "/bin/true"]) == 70


def test_the_fence_profile_closes_grok_s_settings_the_git_folder_and_macos_ways_out(tmp_path):
    prof = grok_fence.profile(tmp_path / "co", tmp_path / "t", tmp_path / "gh", 4242, Path("/Users/x"))
    assert '(allow network-outbound (remote ip "localhost:4242"))' in prof and "(deny network*)" in prof
    assert prof.index("(deny network*)") < prof.index("localhost:4242")
    assert '"' + str((tmp_path / "t").resolve()) + '"' in next(l for l in prof.splitlines() if l.startswith("(allow file-write*"))
    for rule in ("(deny job-creation)", "(deny lsopen)", "(deny appleevent-send)", 'global-name-prefix "com.apple.SecurityServer"'):
        assert rule in prof, rule
    writes = next(l for l in prof.splitlines() if l.startswith("(allow file-write*"))
    assert 'gh/sessions"' in writes and "auth\\.json" in writes
    for locked in ("config.toml", "hooks", "skills", "bin", "completions", "bundled", "downloads"):
        assert f"gh/{locked}" not in writes, locked                   # Grok's home is an allowlist
    assert '.git")' in prof and '.git/hooks"' in prof and '/Users/x/.ssh"' in prof and '/Users/x/.claude.json"' in prof
    assert "\\.env(" in prof
