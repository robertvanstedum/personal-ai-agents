"""The delegated builder's one test command: pytest on the runner's own interpreter, with checked arguments.

Started as ``<test python> -I -B builder_pytest.py <arguments>`` from the job's checkout (commands.test_command). A
permission rule can only match the start of a command, so the arguments are checked here: plain relative test paths
inside the checkout (a test id may follow ``::``) and a few flags that change only what is shown or which tests run.
Anything else (``--basetemp``, ``-p``, ``-o``, ``-c``, ``--rootdir``, absolute or ``..`` paths) is refused before pytest
starts, with the reason; ``-o addopts=`` keeps an ini file from adding them back. The tests themselves, and any
conftest.py, still run the project's code with the runner's rights, as the runner's own test run does.

It runs tests only inside a sandbox (docs/specs/builder_tests_sandbox_2026-12-09.md, rule 5): before pytest starts it tries
to create a file next to the checkout, outside it. If that works, nothing confines the tests, so it removes the file and
refuses.

Standard library only: run with -I, it never imports from the checkout.
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

FLAGS = frozenset({"-q", "-qq", "-v", "-vv", "-x", "-rA", "-rf", "--no-header", "--tb=short", "--tb=line", "--tb=no",
                   "--lf", "--co", "--collect-only"})
TAKES_VALUE = frozenset({"-k"})                      # a test-name expression, never a path or a plugin
PATH = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]*(::[A-Za-z0-9_\[\]./:,= -]+)?$")
BASE = ("-B", "-m", "pytest", "-p", "no:cacheprovider", "-o", "addopts=")     # no options from an ini file either


def check(args: list[str]) -> list[str]:
    """The arguments as given when every one is allowed; else SystemExit with the refused one."""
    out, i = [], 0
    while i < len(args):
        a = args[i]
        if a in FLAGS:
            out.append(a)
        elif a in TAKES_VALUE and i + 1 < len(args):
            out += [a, args[i + 1]]
            i += 1
        elif a.startswith("-k") and len(a) > 2 and not a.startswith("-k-"):
            out.append(a)
        elif PATH.fullmatch(a) and ".." not in a.split("::")[0].split("/") and not a.startswith("-"):
            out.append(a)
        else:
            raise SystemExit(f"builder_pytest: refused argument {a!r}. Allowed: test paths inside this checkout "
                             f"(optionally ::test_id), -k <expression>, and {' '.join(sorted(FLAGS))}.")
        i += 1
    return out


def checkout_top(start: Path) -> Path:
    for d in (start, *start.parents):
        if (d / ".git").exists():
            return d
    return start


def confined(start: Path | None = None) -> bool:
    """True when a file cannot be made next to the checkout: the sandbox holds writes to the checkout."""
    probe = checkout_top(Path(start or Path.cwd()).resolve()).parent / f".builder-sandbox-probe-{os.getpid()}"
    try:
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError:
        return True
    os.close(fd)
    os.unlink(probe)
    return False


def main(argv: list[str]) -> None:
    args = check(argv)
    if not confined():
        raise SystemExit("builder_pytest: refused: these tests would run outside the sandbox (rule 5: no sandbox, no "
                         "tests). Say so in your summary; the runner's own test run still checks the build.")
    os.execv(sys.executable, [sys.executable, *BASE, *args])


if __name__ == "__main__":
    main(sys.argv[1:])
