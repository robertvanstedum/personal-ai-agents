"""builder_pytest.py: the builder's test command lets through test paths and display flags only."""
import subprocess
import sys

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


def test_it_runs_pytest_on_its_own_interpreter_with_no_ini_options(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --basetemp=/definitely/not/here\n")
    (tmp_path / "test_one.py").write_text("def test_a(tmp_path):\n    assert tmp_path.exists()\n")
    out = subprocess.run([sys.executable, "-I", "-B", commands.BUILDER_PYTEST, "test_one.py", "-q"], cwd=tmp_path,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and "1 passed" in out.stdout, out.stdout + out.stderr
    refused = subprocess.run([sys.executable, "-I", "-B", commands.BUILDER_PYTEST, "--basetemp=/tmp/x"], cwd=tmp_path,
                             capture_output=True, text=True, timeout=60)
    assert refused.returncode == 1 and "refused argument" in refused.stderr and "passed" not in refused.stdout
