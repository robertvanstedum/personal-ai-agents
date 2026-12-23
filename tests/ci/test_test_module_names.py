"""The nightly run can load every test file together.

pytest imports a test file outside a package by its bare name, so two of them with one name stop the whole
run at collection, and a sibling import can silently get the wrong file. Each directory still passes alone,
which is why nothing else notices (.github/workflows/nightly-tests.yml)."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# The two trees the nightly command names.
SUITES = ("tests", "prototype-lab/projects/project-records-room-poc/tests")


def test_no_two_test_files_outside_packages_share_a_name():
    named = defaultdict(list)
    for suite in SUITES:
        for path in (REPO / suite).rglob("test_*.py"):
            # adapter_evidence holds frozen copies that collection skips (tests/agent_executor_linux/conftest.py).
            if "adapter_evidence" in path.parts or (path.parent / "__init__.py").exists():
                continue
            named[path.name].append(str(path.relative_to(REPO)))
    assert {name: paths for name, paths in named.items() if len(paths) > 1} == {}


def test_no_test_imports_from_a_bare_conftest():
    """With several folders on one command line, "conftest" is whichever folder pytest loaded last."""
    assert [str(path.relative_to(REPO)) for path in (REPO / "tests").rglob("*.py")
            if re.search(r"^\s*(from conftest import|import conftest)", path.read_text(), re.M)] == []
