# The delegated builder runs the tests (INIT-0024, Mac runner), 9 Dec 2026

Status: v0.3. v0.2 is on both Mac runners (staging 9 Dec 14:53, production 16:34 CST, ticket 874) and proven in a
staging build; v0.3 (git read rules) is on the staging runner first. Draft PR 875.

## The problem, from the job's own record

Master Craftsman's delegated builds (Claude Code on the Mac's version 1 runner) ship tests that the builder has never
run. In the PR 872 build (job `d90ce371-…-g1`, 9 Dec) the builder's session record shows:

- `python -m pytest …` → `command not found: python`. The runner's PATH (`~/.local/bin:/opt/homebrew/bin:/usr/bin:/bin`)
  has no `python`.
- `python3 -m pytest …` → allowed, but `/opt/homebrew/bin/python3` (3.14) has no pytest.
- Then 17 tries to install pytest (pip, pip3, `python3 -m pip`, `uv`), all refused as they should be.
- `git fetch origin …` twice → refused. The checkout has no remote at all (`workspace.prepare` removes it), so a fetch
  could not work anyway. The two commits it wanted were already in the checkout and it read them with `git show`.

pytest itself has been on the builder's allowed list since the owner's decision of 27 Nov (#693). What is missing is a
Python that has the project's test packages. The runner already has one: `--test-python`
(`~/Projects/personal-ai-agents/venv/bin/python`), which it uses for its own test run after the build.

## The change

```
 runner (run_once)              commands.argv(..., test_python)            the builder (claude -p)
 ┌─────────────────────────┐    ┌──────────────────────────────────┐       ┌──────────────────────────────────┐
 │ cfg.test_command[0]     │──▶ │ allowed: Bash(<py> -I -B          │──────▶│ <py> -I -B builder_pytest.py      │
 │ (the --test-python one) │    │   <bundle>/builder_pytest.py:*)   │       │   tests/cos/test_x.py -q          │
 └─────────────────────────┘    │ denied: pip, pip3, uv, … -m pip   │       └───────────────┬──────────────────┘
                                │ preamble names the command        │                       ▼
                                └──────────────────────────────────┘       ┌──────────────────────────────────┐
                                                                           │ builder_pytest.py: paths, -k, -q, │
                                                                           │ -v, -x, --tb only; else refused   │
                                                                           │ exec <py> -B -m pytest -p          │
                                                                           │   no:cacheprovider -o addopts=     │
                                                                           └──────────────────────────────────┘
```

- **Runner.** Passes its own test interpreter to the command builder. With no `--test-python`, nothing changes.
- **Command builder.** For a Claude Code build only, adds one allowed rule: the exact absolute command
  `<py> -I -B <bundle>/builder_pytest.py`. It denies installing by name. The preamble names that command and the
  arguments it takes, says nothing can be installed, and says the checkout has no remote, so commits a brief names are
  read with `git show`. A path a rule cannot hold exactly (relative, spaces, `..`, shell characters) leaves the build as
  it was. Codex and research are unchanged.
- **builder_pytest.py.** A permission rule matches only a command's start, so this checks the rest. It lets through
  relative test paths inside the checkout (`path::test` too), `-k <expression>`, and display flags (`-q`, `-v`, `-x`,
  `--tb=…`, `-rA`, `--co`). It refuses everything else before pytest starts, including `--basetemp`, `-p`, `-o`, `-c`,
  `--rootdir`, absolute and `..` paths. It runs pytest with `-o addopts=`, so an ini file cannot add options back.
  Standard library only, started with `-I`, so it never imports from the checkout.
- **Not changed:** PATH, the launch policy (`launch_policy.json` and its digest), the environment's deny list, network,
  the checkout, the runner's own test run and its result, publishing.

## Choices and why

- **The absolute command, not PATH.** Putting the venv first on PATH would need PATH as a launch extra, a change to the
  launch policy and its recorded digest. The absolute command needs neither.
- **A checked command, not a bare prefix rule.** With `Bash(<py> -m pytest:*)` any pytest option would pass, and some
  are destructive: pytest 9 deletes a given `--basetemp` folder (the cross review showed `--basetemp=<the owner's
  checkout>`).
- **pip stays refused.** The interpreter is the owner's project venv, shared with the runner's own test run. It already
  has what the tests need: the runner's run passed 2,191 tests on PR 872.
- **No `git fetch`.** There is no remote to fetch from, by design. The commits a brief can name are in the runner's
  mirror, and the clone carries their objects. `git show` needs no rule: Claude Code allows it as a read-only command
  with its own list of safe options. An explicit rule would skip that check (`git show --output=<file>` writes a file).
- **`-B`.** No bytecode is written next to the source or into the venv.

## What this does not stop (stated plainly)

The tests, and any `conftest.py`, run the project's code with the runner's rights, and the builder writes tests. Code
in a test can do what that user can: start pip through a subprocess (changing the shared venv), reach the network,
write or delete files outside the checkout. That was already allowed in principle on 27 Nov (`python3 -m pytest` on the
allowed list), but it did nothing in practice, because that Python had no pytest. This change makes it work. The limits
that remain are the builder's own instructions, the independent review of every result, the runner's own test run,
and that nothing it makes is merged without the owner. A real limit needs an OS sandbox around the tests (Claude
Code's sandbox, or a container), which is proposed as a follow-up, not built here.

## Installing it

- `scripts/mc_host/install_builder_tests.sh dev|prod [--check] [--restore] [--no-restart]`. It adds
  `builder_pytest.py`, replaces `commands.py` with this commit's, and patches `runner.py` with
  `scripts/mc_host/patches/builder_runs_tests_runner.patch`. The installed `runner.py` is not main's (it still opens
  draft pull requests), so it is patched, not replaced.
- The installed files must have the expected hashes before, and the results the tested hashes after; anything else
  stops with nothing changed. The new files go in first (the new `commands.py` works with the old `runner.py`), then
  `runner.py`. If a step fails, the old files are put back. They are kept, and `--restore` puts them back.
- It runs only while the runner holds no job: its work folder is empty, and no unfinished stage was written in the
  last 15 minutes (a claimed job writes its stage before its workspace exists).
- The staging runner (`dev`) first, then a proof run. The production runner only on the owner's yes, with a ticket.

## Tests

- `tests/mc_delegation_runner/test_build_publish.py`: the exact command and rules, refusal of unusable paths, Codex and
  research unchanged, the runner passes its interpreter.
- `tests/mc_delegation_runner/test_builder_pytest.py`: allowed arguments pass as given, 16 kinds of others are refused,
  and a real run ignores an ini file's `addopts`.
- `tests/mc_delegation_runner/test_install_builder_tests.py`: install, the way back, a failure halfway, a busy runner,
  a missing backup and refusals, against a fake runner folder holding a copy of the installed `runner.py`
  (`fixtures/installed_runner_64dc69e7.py`); the script's hashes are the files'.

## Proof on staging

One small delegated build on the staging runner whose brief asks for one change and its test. Done when the builder's
session record shows `<py> -B -m pytest` ran with a real result, and the job reports no refused install or fetch.
Under $2, approved first.

## Cross review

- **Reviewer:** a fresh Claude Code reviewer agent, read-only, given the code and not the author's conclusions (Codex
  has no quota until 11 Dec 08:17 UTC). Reviewed v0.1 (commit 53c5a3d2).
- **Verdict:** approve with changes.
- **What changed because of it:**
  1. Install order and failure: new files first, `runner.py` last; a failed step puts the old files back (was: a
     half-installed runner refuses every job as `cost_limit_unenforceable`).
  2. The bare `Bash(<py> -B -m pytest:*)` rule let any pytest option through (`--basetemp=<the owner's checkout>`
     deletes it). Replaced by `builder_pytest.py`, which checks the arguments. "Not more than before" was wrong and
     is replaced by "What this does not stop".
  3. `Bash(git show:*)` dropped: the CLI already allows `git show` with a safe-option check; the rule skipped it.
  4. The idle check also sees a claimed job with no workspace yet (a recent unfinished stage).
  5. Restore with no backup ends with the intended message; the fixture's origin is recorded (`fixtures/README.md`).
- **Then (v0.3, the owner's follow-up, 9 Dec):** the `git status`, `git diff` and `git log` rules (from 27 Nov) are
  dropped too. The installed CLI (2.1.76) has its own safe-option lists for all four git reads, and none holds
  `--output`; an explicit rule skipped them, so `git diff --output=<file>` could write a file. With the runner's test
  interpreter, the bare `python -m pytest`, `python3 -m pytest` and `pytest` rules go as well: they would pass any option
  if that Python ever had pytest. `git add` keeps its rule (it writes). The installer upgrades the first version
  (commands.py only).
- **Settled by the proof:** the reviewer could not prove that a rule holding an absolute path matches as the others do.
  The PR 872 fix build (job j-b18bf25df40541ae, draft PR 873) ran it twice: 1 failed then 22 passed.
