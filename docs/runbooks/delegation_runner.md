# The delegation runner

A small program that is always on, on the owner's Mac. When the owner signs off a job for Claude Code or Codex, the runner
fetches it, starts the agent in a fresh copy of the code, tests what it built and sends the result back.

```
 Master Craftsman or            Portal and its database            Runner on the Mac             GitHub
 Chief of Staff proposes  --->  keep the signed-off job   <---     asks for a job,        --->   one branch and a
 a job; the owner says yes      and show its result       --->     runs it, tests it             draft pull request
```

- **Portal:** holds the job. It never calls the Mac; the runner calls out over HTTPS, so nothing on the Mac is open to the internet.
- **Runner:** takes one job at a time and holds it for 120 seconds, renewed while it works. If the runner goes away, the hold ends.
- **Agent:** Claude Code or Codex. It gets no credential, cannot push, and works only in that fresh copy.
- **Safety rule:** nothing starts without the owner's yes to that exact job, and the runner never merges or deploys.

## Two runners

| | Production | Staging |
|---|---|---|
| launchd job | `ai.minimoi.delegation-runner.prod` | `ai.minimoi.delegation-runner.dev` |
| Name in the record | `mac-prod-1` | `mac-dev-1` |
| Folder | `~/minimoi-runtime/runner-prod` | `~/minimoi-runtime/runner-dev` |

In each folder, `bundle/` is the code that runs, `runner.log` the log, `artifacts/` the results and `work/` the copies it works in.
The bundle is a copy: a merge, a release or a branch switch never changes it. **A fix to the runner reaches it only when someone
installs it.** The code is in `core/mc_delegation_runner/`; the portal's side is in `core/mc_delegation_dispatcher/`.

## Is it up?

```bash
launchctl list | grep delegation-runner
```

```bash
tail -3 ~/minimoi-runtime/runner-prod/runner.log
```

A process number in the first column, and `{"state": "idle"}` as the newest line, mean it is up and free. `pass_failed` means it
could not reach the portal or GitHub; it tries again by itself. In chat, either partner answers "is the runner up?" from its last contact.

The 15-minute check-in tells the owner, once, when a free runner has not reported:

- for 15 minutes while the Mac itself is on (its supervision sync still calls; this needs the contacts table of supervision migration 003);
- for 24 hours in any case. A Mac that sleeps overnight is not a fault.

## What stops when it stops

- Jobs for Claude Code and Codex wait. After 5 minutes the check-in says that no runner picked the job up.
- A job that was running ends without a result. The check-in says it went silent.
- Nothing else stops: chat, voice, Curator, the language domains and tracked tasks do not use it.

The Mac has to be on, awake and online, with the owner signed in.

## Restart

Only when it is free (the newest log line is `idle`): a restart ends a running job.

```bash
launchctl kickstart -k gui/$(id -u)/ai.minimoi.delegation-runner.prod
```

launchd also starts it at sign-in and again after a crash.

## Install, update, switch off

First time, or to take the whole runner from `main`:

1. Mac: `bash scripts/mc_host/install_delegation_runner.sh`. It prints the token's SHA-256 and loads the launchd job.
2. EC2: `sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh runner on <sha256>`.
3. Check that the next check-in lists the runner, then ask for a small research job.

**Read this before you run the installer again:** from INIT-2026-0024 on, the runner in this repository no longer pushes or opens
pull requests. A separate publisher will do that, and it is not set up yet. Until it is, a runner installed from that code ends a
build with `not published: trusted_publisher_required`. To keep draft pull requests, update the single file that needs the fix.

A single file, when the runner is free: copy the old file to `~/minimoi-runtime/runner-prod/backup-<date>/`, replace it in
`bundle/`, restart as above, and wait for `idle`. To go back, copy the old file in again and restart.

Off: on EC2 `deploy_mc_container_ec2.sh runner off`; on the Mac
`launchctl bootout gui/$(id -u)/ai.minimoi.delegation-runner.prod`.

## Limits and what a job does

- Research: Claude Code up to 2 USD per job; Codex on the owner's plan, read-only, 30 minutes (`CODEX_DEADLINE_S` in
  `core/mc_delegation_dispatcher/relay.py`). One job at a time.
- Builds (#693; the owner's decisions of 27 Nov 2026). A build goes to Claude Code only, after the owner's yes to that
  exact proposal, capped at 10 USD and 60 minutes (`BUILD_COST_CAP_USD`, `BUILD_DEADLINE_S` in the same file). What
  happens on the Mac, in order:
  1. A fresh clone at the exact commit of `main`, never reused, on a new local branch `mc/<job>`, where `<job>` is
     the first 8 hex digits of the request id plus `-g<generation>` (for example `mc/0f3a9c2e-g1`). The clone has no
     remote and refuses pushes.
  2. Claude Code edits files there. It may run a fixed list of commands and nothing else: `python -m pytest`,
     `python3 -m pytest`, `pytest`, `git status`, `git diff`, `git log`, `git add`, `node --check`. `git push`, `gh`,
     `curl`, `wget`, web fetch and web search are denied by name; any other shell command is refused. It gets no
     credential and does not commit.
  3. After it exits with success, the runner itself commits everything on the branch as
     `MiniMoi delegated build <noreply@minimoi.ai>`, with the message `Delegated build <job>` (plus `(#n)` when the
     brief names an issue) and a `Co-Authored-By: Claude` line. No changes: no commit.
  4. The runner then runs the tests itself: `pytest -q -x --no-header -p no:cacheprovider` on the `tests/<name>`
     directories that match the changed source paths and on changed test files, for at most 10 minutes. It records
     the command, the exit code, the last lines and the duration. If no test path matches, the record says
     `no_tests_selected`. A failing or timed-out test run does not fail the job; it is reported.
  5. Runners installed before INIT-2026-0024 (both, today), started with `--publish-repo` (the installer passes it):
     the runner pushes that one branch to GitHub and opens a draft pull request whose text states the job, the base commit, the start of the
     brief and the runner's own test result. A failed publish does not fail the job; the result says
     `not published: <code>`.
  6. The result note ends with fixed lines: branch, commit, changed yes/no, the test command with its exit code and
     last line, and the pull request link or why there is none. The patch stays on the Mac as before
     (`~/minimoi-runtime/runner-prod/artifacts/<task>.patch`), with the test record beside it (`<task>.tests`).
- The publish credential. The runner gets it at publish time, outside Claude Code, keeps it in memory for that one
  publish and writes it nowhere: not on a command line, not in git configuration, not in a log, a stage file, the
  result or an artifact. `--publish-credential` chooses the source:
  - `gh` (the default, for now): the Mac's existing GitHub login, read with `gh auth token`. That login can write to
    every repository the owner has. The runner uses it for this one repository, this one branch and one draft pull
    request.
  - `keychain` (narrower, for later): a fine-grained token limited to `robertvanstedum/personal-ai-agents` with
    Contents: write and Pull requests: write, which the owner creates and stores with
    `security add-generic-password -s minimoi_delegation_publish -a prod -w`. Install with
    `MINIMOI_PUBLISH_CREDENTIAL=keychain bash scripts/mc_host/install_delegation_runner.sh`.
  - No credential from the chosen source: the build still completes, and its result says
    `not published: no_publish_credential`.
  - Issue #695 will replace this step with a central GitHub service; it lives in one module,
    `core/mc_delegation_runner/publish.py`.
- What a build never does: merge, mark a pull request ready, review or approve, release, deploy to any environment,
  force-push, push any branch other than its own `mc/<job>`, push a tag, or delete a branch. There is no code for
  any of these. A pull request for the branch is looked up before one is opened, so a runner restart mid-publish
  opens no second one. Stop pressed before the publish step means nothing is pushed.
- The runner's own test run needs an interpreter with pytest and the project's dependencies: the installer passes
  `--test-python` with `MINIMOI_BUILD_TEST_PYTHON`, or the installing checkout's `venv/bin/python` when it exists.
  Without one the test record will show that pytest could not run.
- Codex runs with `--ignore-user-config`: a delegated job carries none of the owner's settings or MCP servers.
