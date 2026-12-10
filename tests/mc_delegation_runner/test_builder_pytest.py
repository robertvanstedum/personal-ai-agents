"""builder_pytest.py: the builder's test command lets through test paths and display flags only."""
import errno
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core.mc_delegation_runner import builder_pytest as B
from core.mc_delegation_runner import commands


@pytest.mark.parametrize("args", [[], ["tests/cos/test_x.py"], ["tests/cos", "-q", "-x"], ["tests/a.py::test_b", "-v"],
                                  ["tests/a.py::T::test_c[case-1]"], ["-k", "nudge and not slow", "tests/cos"],
                                  ["-knudge"], ["--tb=short", "-rA", "tests/x_test.py"]])
def test_paths_and_display_flags_pass_as_given(args):
    assert B.check(args) == args


@pytest.mark.parametrize("bad", ["--basetemp=/Users/someone/Projects/x", "--basetemp", "-p", "-o",
                                 "-c", "--rootdir=/", "/abs/tests", "../outside/test_x.py", "tests/../../x.py",
                                 "--confcutdir=/", "-W", "--import-mode=append", "tests/x.py;rm", "$(x)", "-k"])
def test_anything_else_is_refused_before_pytest_starts(bad):
    with pytest.raises(SystemExit, match="refused argument"):
        B.check(["tests/x.py", bad])


SANDBOX_EXEC = "/usr/bin/sandbox-exec"
needs_sandbox = pytest.mark.skipif(not os.path.exists(SANDBOX_EXEC), reason="macOS sandbox-exec")


def checkout(tmp_path):
    top = tmp_path / "work" / "job-g1"
    (top / ".git").mkdir(parents=True)
    (top / "pytest.ini").write_text("[pytest]\naddopts = --basetemp=/definitely/not/here\n")
    (top / "test_one.py").write_text("def test_a(tmp_path):\n    assert tmp_path.exists()\n")
    return top


def confined_run(top, *args, marker="1"):
    """Close to Claude Code's sandbox: writes only in the checkout and the job's temporary folder beside it."""
    tmp = commands.fresh_builder_tmp(top)
    profile = (f'(version 1)(allow default)(deny file-write* (subpath "{os.path.realpath(top.parent.parent)}"))'
               f'(allow file-write* (subpath "{os.path.realpath(top)}") (subpath "{os.path.realpath(tmp)}"))')
    env = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "TMPDIR": str(tmp)}
    if marker:
        env["SANDBOX_RUNTIME"] = marker
    return subprocess.run([SANDBOX_EXEC, "-p", profile, sys.executable, "-I", "-B", commands.BUILDER_PYTEST, *args],
                          cwd=top, capture_output=True, text=True, timeout=120, env=env)


def plain_run(top, *args, **env):
    return subprocess.run([sys.executable, "-I", "-B", commands.BUILDER_PYTEST, *args], cwd=top, capture_output=True,
                          text=True, timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **env})


@pytest.mark.parametrize("env", [{}, {"SANDBOX_RUNTIME": "1"}])     # no marker; a marker but nothing confines
def test_outside_a_sandbox_it_refuses_and_leaves_nothing(tmp_path, env):
    top = checkout(tmp_path)
    out = plain_run(top, "test_one.py", **env)
    assert out.returncode == 1 and "outside the sandbox" in out.stderr and "passed" not in out.stdout
    assert sorted(p.name for p in top.parent.iterdir()) == ["job-g1"]


def test_only_a_sandbox_refusal_counts_as_confined(tmp_path, monkeypatch):
    top = checkout(tmp_path)
    monkeypatch.setenv("SANDBOX_RUNTIME", "1")
    assert B.confined(top) is False                                  # the file could be made: nothing confines
    for code, want in ((errno.EPERM, True), (errno.ENOSPC, False), (errno.EROFS, False), (errno.EACCES, False)):
        def refuse(*a, code=code):
            raise OSError(code, os.strerror(code))
        monkeypatch.setattr(B.os, "open", refuse)
        assert B.confined(top) is want, errno.errorcode[code]
    monkeypatch.delenv("SANDBOX_RUNTIME")
    assert B.confined(top) is False                                  # no marker: never confined


@needs_sandbox
def test_inside_a_sandbox_it_runs_pytest_on_its_own_interpreter_with_no_ini_options(tmp_path):
    top = checkout(tmp_path)
    out = confined_run(top, "test_one.py", "-q")
    assert out.returncode == 0 and "1 passed" in out.stdout, out.stdout + out.stderr
    assert not list(top.glob("pytest-of-*"))                         # temp files stayed under .git, not committed
    refused = confined_run(top, "--basetemp=/tmp/x")
    assert refused.returncode == 1 and "refused argument" in refused.stderr and "passed" not in refused.stdout
    assert confined_run(top, "test_one.py", marker="").returncode == 1   # the sandbox without the marker: refused


@needs_sandbox
def test_a_test_cannot_write_outside_the_checkout_inside_the_sandbox(tmp_path):
    top = checkout(tmp_path)
    target = tmp_path / "outside.txt"
    (top / "test_escape.py").write_text(f"def test_w():\n    open({str(target)!r}, 'w').write('x')\n")
    out = confined_run(top, "test_escape.py", "-q")
    assert out.returncode == 1 and "PermissionError" in out.stdout and not target.exists()


def test_the_build_command_line_carries_the_sandbox_rules(tmp_path):
    py = "/Users/someone/project/venv/bin/python"
    c = commands.argv("claude-code", "build", "x", tmp_path, test_python=py)
    settings = json.loads(c[c.index("--settings") + 1])
    doc = settings["sandbox"]
    assert doc["enabled"] is True and doc["allowUnsandboxedCommands"] is False and doc["autoAllowBashIfSandboxed"] is False
    assert doc["network"] == {"allowedDomains": [], "allowLocalBinding": False}
    home = str(Path.home())
    reads = doc["filesystem"]["denyRead"]
    # Two slashes: Claude Code reads a one-slash path in --settings relative to the settings file's own folder.
    assert all(r.startswith("//") and not r.startswith("///") for r in reads)
    assert {f"/{home}/.ssh", f"/{home}/.aws", f"/{home}/.config/gh", f"/{home}/minimoi-runtime/credentials",
            f"/{home}/.claude/.credentials.json", f"/{home}/.codex", f"/{home}/Projects/**/.env"} <= set(reads)
    # Beyond the CLI's own defaults, only the job's temporary folder, outside the checkout (#177's builds, 10 Dec).
    assert doc["filesystem"]["allowWrite"] == ["/" + str(commands.builder_tmp(tmp_path))]
    tmp = commands.builder_tmp(tmp_path)                      # outside the checkout (#177's builds, 10 Dec)
    assert settings["env"] == {"TMPDIR": str(tmp), "CLAUDE_TMPDIR": str(tmp), "CLAUDE_CODE_TMPDIR": str(tmp)}
    assert tmp.is_dir() and tmp_path not in tmp.parents
    assert "sandbox" in c[2] and "$TMPDIR" in c[2]
    assert "--settings" not in commands.argv("claude-code", "build", "x", tmp_path / "other")   # unchanged without it
