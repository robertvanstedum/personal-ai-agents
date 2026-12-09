# The delegated builder runs the tests (INIT-0024, Mac runner), 9 Dec 2026

Status: v0.1, built on `claude/builder-runs-tests`, cross review below. Not yet on any Mac runner.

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
 runner (run_once)                       commands.argv(..., test_python)               the builder (claude -p)
 ┌──────────────────────────┐            ┌───────────────────────────────┐            ┌─────────────────────────────┐
 │ cfg.test_command[0]      │──────────▶ │ allowed: Bash(<py> -B -m      │──────────▶ │ runs <py> -B -m pytest      │
 │ (the --test-python one)  │            │   pytest:*), git show         │            │ from the checkout's top     │
 └──────────────────────────┘            │ denied: pip, pip3, uv,        │            │ no fetch: commits are local │
                                         │   python[3] -m pip, <py> -m pip│            └─────────────────────────────┘
                                         │ preamble names the command    │
                                         └───────────────────────────────┘
```

- **Runner.** Passes its own test interpreter to the command builder. With no `--test-python`, nothing changes.
- **Command builder.** For a Claude Code build only, adds one allowed rule, the exact absolute command
  `Bash(<py> -B -m pytest:*)`, and `Bash(git show:*)`. It denies installing by name. The preamble tells the builder that
  exact command, that nothing can be installed, and that the checkout has no remote, so commits a brief names are read
  with `git show`. A path that a rule cannot hold exactly (relative, spaces, `..`, shell characters) leaves the build as
  it was. Codex and research are unchanged.
- **Not changed:** PATH, the launch policy (`launch_policy.json` and its digest), the environment's deny list, network,
  the checkout, the runner's own test run and its result, publishing. Safety rule kept: nothing installs, nothing pushes.

## Choices and why

- **The absolute command, not PATH.** Putting the venv first on PATH would need PATH as a launch extra, a change to the
  launch policy and its recorded digest. The absolute command needs neither, and it is the same interpreter and the
  same flags as the runner's own test run.
- **pip stays refused.** The interpreter is the owner's project venv, shared with the runner's own test run. It already
  has what the tests need (the runner's run passed 2,191 tests on PR 872). Installing into it from a job would change
  the owner's environment for everyone.
- **`-B`.** No bytecode is written next to the source or into the venv by the builder's runs.
- **No `git fetch`.** There is no remote to fetch from, by design. Adding one would widen what the job can reach.
  The runner's mirror already holds every commit the brief can name, and the clone carries their objects.
- **Not more than before.** Running pytest runs the project's code, and the builder writes tests. That was already true
  of the allowed `python3 -m pytest` and was accepted on 27 Nov. Today's change gives that command a Python that works.
  Database tests skip: the environment's deny list never passes a DSN.

## Installing it

- `scripts/mc_host/install_builder_tests.sh dev|prod [--check] [--restore]`. It replaces `commands.py` with this
  commit's and patches `runner.py` with `scripts/mc_host/patches/builder_runs_tests_runner.patch`. The installed
  `runner.py` is not main's (it still opens draft pull requests), so it is patched, not replaced.
- Both files must have the expected hashes before, and the results must have the tested hashes after. Anything else
  stops with nothing changed. The old files are kept, and `--restore` puts them back. It restarts the runner only
  while it holds no job.
- The staging runner (`dev`) first, then a proof run. The production runner only on the owner's yes, with a ticket.

## Tests

- `tests/mc_delegation_runner/test_build_publish.py`: the exact command and rules, refusal of unusable paths, Codex and
  research unchanged, the runner passes its interpreter.
- `tests/mc_delegation_runner/test_install_builder_tests.py`: install, the way back and refusals against a fake runner
  folder holding a copy of the installed `runner.py` (`fixtures/installed_runner_be0d9b34.py`).

## Proof on staging

One small delegated build on the staging runner whose brief asks for one change and its test. Done when the builder's
session record shows `<py> -B -m pytest` ran with a real result, and the job reports no refused install or fetch.
Under $2, approved first.

## Cross review

(added below once done)
