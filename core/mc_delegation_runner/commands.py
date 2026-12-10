"""How a delegated task is started for each agent CLI. Argument vectors only, never a shell.

These match the installed CLIs on the Mac runner (claude 2.1.x, codex-cli 0.145.x) as of 20 Oct
2026, and are an activation gate, not a claim: authentication, terms, sandbox behaviour,
cancellation and one real round trip must be verified before the runner is enabled.

research  read-only: Read/Grep/Glob only, answered as text; no edits, shell or network.
build     workspace-write: edits only inside the fresh checkout; no network for Codex's sandbox.
          Claude Code (#693, Robert's decision 3 of 27 Nov 2026) may also run a fixed list of commands and nothing
          else: the test runner and ``git add`` (BUILD_ALLOWED); local git reads are the CLI's own read-only commands. git push, the GitHub CLI, curl,
          wget and the web tools are denied by name (BUILD_DISALLOWED); every other shell command needs an approval
          that print mode cannot give, so it is refused. It does not commit: the runner does, after it exits.
          When the runner has a test interpreter (``--test-python``, the one its own test run uses), the builder is
          given one exact command by absolute path, ``<interpreter> -I -B builder_pytest.py <paths>``: the Mac's PATH
          has no ``python`` and its ``python3`` has no pytest (seen in the PR 872 build, 9 Dec). builder_pytest.py lets
          through only test paths and a few display flags (a rule matches only a command's start). Installing stays
          refused (pip, uv), and the builder is told the checkout has no remote: commits a brief names are already in it.
"""
from __future__ import annotations

import json
import shutil
import re
import sys
from pathlib import Path

# fakework/1 (spec v0.5 §9.3), the test worker: run by this runtime's own interpreter, isolated, from the bundle.
FAKEWORK = str(Path(__file__).resolve().with_name("fakework.py"))
BUILDER_PYTEST = str(Path(__file__).resolve().with_name("builder_pytest.py"))
GROK_FENCE = str(Path(__file__).resolve().with_name("grok_fence.py"))
GROK_BINARY = str(Path.home() / ".grok" / "bin" / "grok")      # Grok CLI's own install location (1.0.104, 10 Dec)

PREAMBLE = (
    "You are working on a delegated MiniMoi task in an isolated checkout at an exact commit. "
    "Do not push, merge, deploy, change credentials or contact external services. "
    "Your result is reviewed independently before anything is used.\n\n"
)

# Claude Code, build only. The runner commits, runs the tests itself and reports them (runner._build_steps).
BUILD_PREAMBLE = (
    "This is a build: you are on a branch the runner made for this job. Edit files in this checkout only. "
    "Run the tests that cover what you changed with pytest (python -m pytest <paths>); git status, git diff, "
    "git log and git add are also available, and no other shell command is. Do not commit: the runner commits your "
    "changes after you finish, runs the tests itself and reports its own result. End your answer with a short "
    "summary: what you changed, and which tests you ran with their real results. If you ran none, or any failed, "
    "say so plainly.\n\n"
)
# git status, diff, log and show need no rule: Claude Code allows them as read-only commands with its own list of safe
# options (checked in the installed 2.1.76, 9 Dec). A rule for them skips that list, so `git diff --output=<file>` could
# write a file; the rules went in the builder-tests change. git add writes, so it keeps its rule.
BUILD_ALLOWED = ("Bash(python -m pytest:*)", "Bash(python3 -m pytest:*)", "Bash(pytest:*)", "Bash(git add:*)",
                 "Bash(node --check:*)")
# With the runner's test interpreter the bare pytest rules go: they would pass any option (--basetemp deletes a folder).
BUILD_ALLOWED_CHECKED = ("Bash(git add:*)", "Bash(node --check:*)")
BUILD_DISALLOWED = ("Bash(git push:*)", "Bash(gh:*)", "WebFetch", "WebSearch", "Bash(curl:*)", "Bash(wget:*)")
# With the runner's test interpreter: one exact test command whose arguments builder_pytest.py checks; installing refused.
_TEST_PYTHON = re.compile(r"^/[A-Za-z0-9_./+-]+$")     # an absolute path a permission rule can hold as it is
BUILD_INSTALL_DENIED = ("Bash(pip:*)", "Bash(pip3:*)", "Bash(uv:*)", "Bash(python -m pip:*)", "Bash(python3 -m pip:*)")


# The sandbox around every command the builder starts (docs/specs/builder_tests_sandbox_2026-12-09.md, rules 1-5).
# Claude Code (2.1.76) runs each shell command under macOS sandbox-exec. Writes: the checkout ("."), its own temporary
# folder and a few fixed paths of its own (/tmp/claude, ~/.npm/_logs, ~/.claude/debug); .git/hooks and .git/config stay
# protected. TMPDIR, CLAUDE_TMPDIR and CLAUDE_CODE_TMPDIR all point at the job's own temporary folder, beside the work
# folder and outside every checkout (builder_tmp): never committed, and code that refuses to write inside the code tree
# (QueueStore) works in tests (#177's builds, 10 Dec: tmp_path inside the checkout failed 8 tests). It is emptied when
# the next job starts (the runner runs one job at a time). This also keeps the launchd TMPDIR (/var/folders/..) and the
# shared /tmp/claude-<uid> out of the write list. Paths in --settings need two slashes to be absolute: one slash is read
# relative to the settings file's folder. builder_pytest.py refuses to run tests outside a sandbox (rule 5).
SECRET_READS = (".ssh", ".aws", ".config/gh", ".netrc", ".gnupg", ".docker/config.json", "minimoi-runtime/credentials",
                ".claude/.credentials.json", ".claude.json", ".codex", "Projects/**/.env")
BUILDER_TMP_SUFFIX = "-builder-tmp"


def builder_tmp(task_dir: Path) -> Path:
    """The job's temporary folder: <work>-builder-tmp/<task>, beside the runner's work folder, outside the checkout."""
    task_dir = Path(task_dir)
    return task_dir.parent.with_name(task_dir.parent.name + BUILDER_TMP_SUFFIX) / task_dir.name


def fresh_builder_tmp(task_dir: Path) -> Path:
    """builder_tmp, made empty: whatever an earlier job left there goes (one job at a time per runner)."""
    tmp = builder_tmp(task_dir)
    shutil.rmtree(tmp.parent, ignore_errors=True)
    tmp.mkdir(parents=True)
    return tmp


def sandbox_settings(task_dir: Path, home: Path | None = None) -> str:
    """The --settings document for a Claude Code build: the sandbox on, no way out, nothing allowed out."""
    home, tmp = Path(home or Path.home()), str(builder_tmp(task_dir))
    return json.dumps({
        "env": {"TMPDIR": tmp, "CLAUDE_TMPDIR": tmp, "CLAUDE_CODE_TMPDIR": tmp},
        "sandbox": {
            "enabled": True, "autoAllowBashIfSandboxed": False, "allowUnsandboxedCommands": False,
            "network": {"allowedDomains": [], "allowLocalBinding": False},
            # Its temporary folder sits outside the checkout, so it is granted by name (two slashes: absolute).
            "filesystem": {"denyRead": ["/" + str(home / p) for p in SECRET_READS], "allowWrite": ["/" + tmp]}}},
        sort_keys=True, separators=(",", ":"))


def test_command(test_python) -> str | None:
    """The builder's own test command for ``test_python``, or None when there is none or a path cannot sit in a rule."""
    path = str(test_python or "")
    for p in (path, BUILDER_PYTEST):
        if not _TEST_PYTHON.fullmatch(p) or ".." in p.split("/"):
            return None
    return f"{path} -I -B {BUILDER_PYTEST}"


def build_preamble(test: str | None, shell: str = "claude") -> str:
    """``shell``: claude (a fixed command list), codex or grok (other commands run, but only inside the sandbox)."""
    if test is None:
        return BUILD_PREAMBLE
    return (
        "This is a build: you are on a branch the runner made for this job. Edit files in this checkout only. "
        f"Run the tests that cover what you changed from the checkout's top folder with exactly `{test} <paths>`: "
        "it runs pytest on a Python that already has the project's test packages. It takes test paths (optionally "
        "path::test), -k <expression>, -q, -v, -x and --tb=short; it refuses other options. Nothing can be installed "
        "(pip and uv are refused). "
        "Tests that need a database or a service this machine does not give you are skipped; say which. "
        + ("git status, git diff, git log, git show and git add are also available, and no other shell command is. "
           if shell == "claude" else
           "Use git status, git diff, git log, git show and git add as needed; other commands may run, but only inside "
           "the sandbox, and fetching, pushing and installing are refused. ") +
        "The checkout has no remote, so do not fetch or pull: commits the brief names are already here, so read them "
        "with git show or git log. Every command runs in a sandbox: it may write only in this checkout and in $TMPDIR, "
        "and has no network; a test that needs more fails, so say which and why. Do not commit: the runner commits your changes after you finish, runs the tests "
        "itself and reports its own result. End your answer with a short summary: what you changed, and which tests you "
        "ran with their real results. If you ran none, or any failed, say so plainly.\n\n"
    )


# Grok CLI (docs/specs/three_builders_2026-12-09.md). Its sandbox cannot block network on macOS, so grok_fence.py runs
# the whole Grok process tree under the runner's own sandbox-exec profile and an xAI-only gate. Inside the fence Grok runs
# in always-approve mode with deny rules: an unknown command it cannot check is not run, a denied one is reported to it,
# and anything that does run is held by the fence (writes: checkout and job temp; network: the gate only). Its tool ids:
# run_terminal_cmd is the shell; search_tool/use_tool and the Call/Fetch/List MCP tools reach MCP servers, so they go.
GROK_TOOLS = {"research": "read_file,list_dir,grep", "build": "run_terminal_cmd,read_file,list_dir,grep,search_replace,write"}
GROK_NEVER = "search_tool,use_tool,web_search,web_fetch,task,CallMcpTool,FetchMcpResource,ListMcpResources"
GROK_DENIED = ("Bash(pip*)", "Bash(pip3*)", "Bash(uv *)", "Bash(*-m pip*)", "Bash(git push*)", "Bash(git fetch*)",
               "Bash(git pull*)", "Bash(git remote*)", "Bash(git config*)", "Bash(gh *)", "Bash(curl*)", "Bash(wget*)")
GROK_TURNS = {"research": 30, "build": 100}


def grok_argv(scope: str, prompt: str, task_dir: Path, binary: str | None) -> list[str]:
    tmp = fresh_builder_tmp(task_dir)
    deny = [a for rule in GROK_DENIED for a in ("--deny", rule)] if scope == "build" else []
    return [sys.executable, "-I", GROK_FENCE, "--checkout", str(task_dir), "--tmp", str(tmp), "--",
            binary or GROK_BINARY, "-p", prompt, "--output-format", "json", "--no-memory", "--no-subagents",
            "--disable-web-search", "--max-turns", str(GROK_TURNS[scope]), "--permission-mode", "bypassPermissions",
            "--tools", GROK_TOOLS[scope], "--disallowed-tools", GROK_NEVER, *deny]


def argv(actor: str, scope: str, brief: str, task_dir: Path, binary: str | None = None,
         test_python: str | None = None) -> list[str]:
    """The argument vector for one task. ``binary`` is the pinned path a version 2 host starts (launch contract, R6.7-d
    step 1; host.yaml ``tools``); without it, version 1's bare names, unchanged for production's runner.
    ``test_python``: the runner's test interpreter; a Claude Code build may then run its exact pytest command."""
    prompt = PREAMBLE + brief
    if actor == "codex":
        sandbox = "read-only" if scope == "research" else "workspace-write"
        # --ignore-user-config: none of the Mac user's Codex settings, MCP servers or model choice (his configured
        # model needs a newer CLI, 26 Oct); --json: events, from which the answer is read (dispatcher_adapter.readable).
        if scope == "build":                    # Codex's sandbox: writes in the checkout and TMPDIR, no network
            if test_command(test_python) is None:
                raise ValueError("codex_build_needs_the_test_command")
            prompt = PREAMBLE + build_preamble(test_command(test_python), shell="codex") + brief
        return [binary or "codex", "exec", "--sandbox", sandbox, "--cd", str(task_dir), "--skip-git-repo-check", "--ephemeral",
                "--ignore-user-config", "--json", "--color", "never", prompt]
    if actor == "claude-code":
        if scope == "research":
            # Read-only tools only, and nothing to approve: plan mode would end in a plan-approval call that
            # print mode denies, returning an empty answer (seen on dev, 21 Oct).
            return [binary or "claude", "-p", prompt, "--output-format", "json", "--permission-mode", "dontAsk",
                    "--tools", "Read,Grep,Glob", "--allowedTools", "Read", "Grep", "Glob"]
        # claude 2.1.x: --allowedTools and --disallowedTools each take a list of rules (checked with --help, 27 Nov).
        test = test_command(test_python)
        allowed = BUILD_ALLOWED if test is None else (f"Bash({test}:*)", *BUILD_ALLOWED_CHECKED)
        denied = BUILD_DISALLOWED if test is None else (*BUILD_DISALLOWED, *BUILD_INSTALL_DENIED,
                                                        f"Bash({test_python} -m pip:*)")
        sandbox = []
        if test is not None:                                                     # with the checked command only
            fresh_builder_tmp(task_dir)
            sandbox = ["--settings", sandbox_settings(task_dir)]
        return [binary or "claude", "-p", PREAMBLE + build_preamble(test) + brief, "--output-format", "json",
                "--permission-mode", "acceptEdits", *sandbox, "--allowedTools", *allowed, "--disallowedTools", *denied]
    if actor == "grok":
        if scope == "research":
            return grok_argv(scope, prompt, task_dir, binary)
        if test_command(test_python) is None:      # it must test its own work (the owner, 10 Dec); the runner refuses
            raise ValueError("grok_build_needs_the_test_command")
        return grok_argv(scope, PREAMBLE + build_preamble(test_command(test_python), shell="grok") + brief, task_dir,
                         binary)
    if actor == "fakework":
        # Its program is the brief itself (no preamble: it must start with "fakework/1"). It has no tools, no network
        # and no provider client; the runtime adds its channel, sink and cap (runner._launch, cost.UNIT_ENFORCERS). A
        # pinned build (fakecli, §9.3) is started by its own path.
        if binary:
            return [binary, "--program", brief]
        return [sys.executable, "-I", "-B", FAKEWORK, "--program", brief]
    raise ValueError("actor_unsupported")
