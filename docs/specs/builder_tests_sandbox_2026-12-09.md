# A sandbox around the delegated builder's commands (INIT-0024, Mac runner), 9 Dec 2026

Status: v0.3, built (owner's yes, 9 Dec), cross reviewed and fixed (below). Not yet on any Mac runner. Follows `builder_runs_tests_2026-12-09.md`, whose section "What this
does not stop" this closes.

## The gap

The builder now runs pytest (`builder_pytest.py`). The tests, and any `conftest.py` the builder writes, run with the
runner's rights. They can start pip in the owner's shared venv, reach the network, or write and delete files outside
the job's checkout. Permission rules cannot stop that: they decide which command starts, not what it does.

## What the installed CLI offers (Claude Code 2.1.76, read from its code, 9 Dec)

- `sandbox.enabled`: on macOS each shell command is wrapped as `env … sandbox-exec -p <profile> <shell> -c <command>`.
  The profile limits writes and reads, and sends network traffic through a local proxy that lets through only
  `sandbox.network.allowedDomains`.
- `sandbox.allowUnsandboxedCommands: false`: the model cannot ask to run a command outside the sandbox.
- `sandbox.autoAllowBashIfSandboxed`: must stay off, so the permission rules still decide what may start.
- `sandbox.filesystem.allowWrite` / `denyWrite` / `denyRead`, `network.allowLocalBinding`, `excludedCommands`.
- Not found: a setting that fails a command when the sandbox cannot start. Whether it then refuses or runs unsandboxed
  is not known.

## The rules (v0, the owner agreed the sandbox on 9 Dec; these are the first list)

Every command the delegated builder starts runs inside the sandbox. For each command:

1. **Writing:** only the job's own checkout and the job's own temporary folder. Everything else on the Mac is
   read-only to it, the owner's repository and the shared venv included.
2. **Reading:** everything it can read today, except places that hold secrets: `~/.ssh`, `~/.aws`, `~/.config/gh`,
   `~/.netrc`, `~/.gnupg`, `~/.docker/config.json`, `~/minimoi-runtime/credentials` and any `.env` file outside the
   checkout.
3. **Network:** none. No address is allowed out. Whether tests may listen on `127.0.0.1` is decided by the proof
   build: off unless a test needs it.
4. **No way out:** a command cannot ask to run outside the sandbox, and being sandboxed never lets a command start that
   the permission rules refuse.
5. **No sandbox, no build:** if the sandbox cannot start, the build stops and says so. It never runs unsandboxed.
6. **What may start is unchanged:** the checked test command (`builder_pytest.py`), `git add`, `node --check`, and
   Claude Code's own read-only git commands. pip, uv, fetch, push and the web stay refused.
7. **Outside it, for now:** the Claude Code program itself (it needs the network for the model), and the runner's own
   steps after the build: its commit, its own test run and the draft pull request.
8. **Changing a rule:** a reviewed change to `commands.py` and this note, installed with the committed script, as any
   runner change. The rules are written in one place in the code and are in every build's command line.

## Proposal

```
 runner ──▶ claude -p … --settings '{"sandbox": {...}}' ──▶ Bash tool ──▶ sandbox-exec ──▶ builder_pytest.py ──▶ tests
                                                                          writes: checkout, temp only
                                                                          network: none
```

- For a Claude Code build only, add `--settings` holding: `enabled: true`, `allowUnsandboxedCommands: false`,
  `autoAllowBashIfSandboxed: false`, no allowed domains, writes to the checkout plus the job's own temporary folder.
  `disableAllHooks: true` as research already has.
- Every allowed command runs inside it: `builder_pytest.py` and the tests, `git add`, `node --check`, and the CLI's
  read-only git commands.
- The runner's own test run after the build is not inside it. It runs the same tests with the runner's rights, as
  today. A follow-up could run that inside `sandbox-exec` too.

## As built

- `commands.py`: `SECRET_READS` and `sandbox_settings()` hold the rules. A Claude Code build with the checked test command
  gets `--settings` with `sandbox.enabled`, `allowUnsandboxedCommands: false`, `autoAllowBashIfSandboxed: false`, no
  allowed domains, no local binding, and the secret folders unreadable. The paths are written with two slashes
  (`//Users/...`): Claude Code reads a one-slash path in `--settings` relative to the settings file's folder.
- Temporary files: the settings' `env` points `TMPDIR`, `CLAUDE_TMPDIR` and `CLAUDE_CODE_TMPDIR` at
  the job's own folder `<work>-builder-tmp/<task>`, beside the runner's work folder and outside the checkout, granted by
  name with `sandbox.filesystem.allowWrite` and emptied when the next job starts (one job at a time per runner).
  Changed 10 Dec (three builders, v0.3): it was `<checkout>/.git/builder-tmp`, inside the code tree, so code that
  refuses to write there (QueueStore) failed in tests; #177's builds had 8 such failures. Probed under Claude Code and
  the Grok fence: `tmp_path` lands outside the checkout, and a write elsewhere is still refused. Without this, the CLI hands sandboxed commands `TMPDIR=/tmp/claude` (which does not
  exist, so Python falls back to the checkout and pytest's files would be committed). It also kept the launchd TMPDIR's
  `/var/folders/<xx>/<yyy>` and the shared `/tmp/claude-<uid>` writable.
- What stays writable, from the CLI's own defaults: the checkout (not `.git/hooks` or `.git/config`), `/tmp/claude`,
  `~/.npm/_logs`, `~/.claude/debug`. The Edit tool may also write those, since the CLI treats the sandbox's write list
  as allowed for edits.
- Rule 5: `builder_pytest.py` runs tests only when Claude Code's `SANDBOX_RUNTIME=1` is set and creating a file next to
  the checkout is refused with EPERM. Anything else, including a full disk, counts as outside. `git add` and
  `node --check` run no project code. If the CLI's platform check or ripgrep fails, it turns the sandbox off for every
  command without a warning: tests then refuse, and the build goes on without them.
- The preamble tells the builder about the sandbox, so a test that needs more is reported, not worked around.
- Tests: `test_builder_pytest.py` runs `builder_pytest.py` under the real macOS `sandbox-exec` with a hand-written
  profile close to the CLI's (not the CLI's own), checks refusals outside it and on non-EPERM errors, and checks the
  command line's exact settings, path form included. Only the proof build shows the CLI's own profile at work.
- Still open: the Keychain service is reachable inside the sandbox, so test code could read keys with `security`.
  With the runner's own commit and draft PR, "no network" does not mean "nothing gets out". A follow-up.

## Cross review (9 Dec)

- Reviewer: a fresh Claude agent (Codex has no quota until 11 Dec 08:17 UTC). It read the CLI code (2.1.76) and tested
  under `sandbox-exec`, without a real build.
- Verdict: needs changes. Findings: (1) the secret paths were read relative to the settings file and protected nothing;
  (2) pytest's temp files would land in the checkout; (3) the write list was wider than rule 1 (launchd TMPDIR,
  `/tmp/claude-<uid>`); (4) the confinement check took a full disk for a sandbox; (5) the Keychain is reachable; (6) the
  tests could pass with a broken sandbox.
- What changed: (1)-(4) fixed as above, each confirmed in the CLI code first; (5) recorded as open; (6) path-form and
  error-code tests added, the rest needs the proof build. Confirmed correct by the reviewer: setting names, `-p` mode,
  no way out, network fully closed (no domains, no Unix sockets, no DNS), `.git/index` writable, the installer.

## For the overall document (ARCHITECTURE, after it has run in production)

"Agents that Master Craftsman starts on the Mac run in a sandbox as a precaution. Codex uses its own sandbox; a Claude
Code build runs each of its commands under macOS `sandbox-exec`, which lets them write only in the job's checkout and a
temporary folder, with no network and no access to credential folders. Tests run only inside it."

## Open questions only a live build answers

1. Does pytest's temporary folder (under `TMPDIR`) need an explicit write path?
2. Do tests that bind `127.0.0.1` need `allowLocalBinding`, and do any tests need the network at all?
3. Can `git add` write `.git/index` in the checkout under the default profile?
4. What happens if `sandbox-exec` cannot start: refused, or unsandboxed? If unsandboxed, the runner must check first.
5. Is the CLI's sandbox the right layer, or should the runner wrap the whole `claude` process in its own
   `sandbox-exec` profile? That would also cover the CLI itself, but it needs network for the model.

## Steps, each waiting on the one before

1. Cross review of this note.
2. Build behind the same `--test-python` condition, with tests on the argument vector.
3. A local check of the profile against `tests/cos` without a model (the `sandbox-exec` command line the CLI builds),
   if it can be reproduced.
4. Staging runner install, then one delegated build as proof. The proof needs the owner's spend approval.
5. Production's runner on the owner's yes, with a ticket.
