# Runbook — build supervision: check-ins and Robert's approvals (#365)

**26 Oct 2026 · Claude Code.** Robert: "check in every 15 minutes on Claude and the build. If there is an issue or
error, or very high stake decision, let me know", and "I don't need MC to approve. I need to know that I need to approve
and tell me." This page covers what runs where, how to turn it on and off, and how to check it.

**Updated 28 Oct 2026: the nudges are retired.** Nothing wakes an agent session any more.
- The "continue" nudge went in #434.
- The `ci_finished` nudge went with Robert's N2 on the host runtime spec (INIT-2026-0011).
- What the check-in does instead is under "The check-in".

## What runs where

| Piece | Where | What it does |
|---|---|---|
| `scripts/agents/stop.py` | the Mac, run by Claude Code / Codex | `line` prints and files the stop line. `ask` files a decision for Robert. `wait` blocks until his answer arrives (run in the background; its exit wakes a Claude Code session). No nudge arrives any more. |
| `scripts/agents/claude_stop_hook.py` | the Mac, Claude Code's Stop hook | files every turn's stop line, and asks once when it is missing. Settings: `scripts/agents/claude-stop-hook.settings.json` |
| `scripts/mc_host/supervision_sync.py` | the Mac, launchd `ai.minimoi.supervision-sync`, every 30 s | outbound HTTPS to `minimoi.ai/internal/supervision/v1/worker`: stops and asks up; answers down into `~/.minimoi/supervision/inbox/<session>/`. The wire still carries an empty `nudges` list until this sync is reinstalled without it. |
| `/internal/supervision/v1/worker` | portal (`minimoi_portal/guild_ui/supervision.py`) | the sync's only path. Its token's SHA-256 is all prod holds. It can report and ask, never answer. |
| `minimoi-supervisor` | EC2, portal image, compose profile `supervisor` | sends each decision to Robert word for word on the approvals bot, records his reply, runs the check-in every 15 min (`core/supervision/watch.py`) |
| "approve D-n" / "no D-n" | the Guild chat (`_owner_decision_command`) | Robert's own owner turn answers that decision into the same record |
| MC persona 0.1.15 | MC's container | MC raises waiting decisions first, never approves, and pushes the rest forward |

Tables: `guild.supervision_*` (`core/supervision/sql/001_supervision.sql`, applied by `mc_prod_db_migrate.sh`).

## What counts as Robert's answer

- **Telegram:** a plain message from Robert's own user id, in his private chat with the approvals bot, sent as a
  reply to the exact message that carried the decision. Forwards, edits, other chats and other senders never count.
  An approval is the whole short reply ("yes", "approved", "ok"). Any reply starting with "no" or "hold" declines.
  Anything else is not counted, and the bot says so.
- **Guild chat:** Robert's own turn "approve D-12" / "no D-12". MC's text never counts.
- The receipt keeps the channel, the ids, his exact words and the SHA-256 of the decision text. The decision must
  still be waiting, unexpired (24 h) and unchanged. The first answer wins.
- An agent acts only on an `approved` receipt for exactly the words it asked.

## The check-in (every 15 min)

The supervisor reads open PRs and their checks, release workflow runs (`deploy.yml`, `deploy-mc-agent.yml`,
`deploy-iotconnect.yml`) and the newest stop line of each agent session. It never calls a model, and it sends nothing to
an agent session. It does two things:

- **Tells Robert once per item:**
  - errors: failed CI, a failed release, an agent in `error`;
  - `blocked` sessions;
  - questions waiting on him that were not filed as decisions;
  - green PRs waiting for his merge;
  - **stalled** sessions:
    - a review waited on for over an hour;
    - a session whose turn ended with no stop line, after 20 min;
    - a session waiting on CI once that PR's CI has finished, with the result. This is told once per stop line and
      conclusion. A re-run that gives a result this stop hasn't had is told again.
- **Records every check-in** in `guild.supervision_checkins`. It sends Telegram only when something is new.

A stalled session doesn't resume by itself. Robert, or MC on his word, hands it its next step.

## Turn on (once)

1. **Robert makes the bot** (about 3 minutes): Telegram → @BotFather → `/newbot` → name "MiniMoi Approvals". Store
   the token as a SecureString in Parameter Store: `/minimoi/production/telegram_approvals_bot_token`. Then open the
   bot and press Start, so it can message him.
2. **Main release** with this change: the portal path stays off and no supervisor runs yet.
3. **MC tag** `mc-agent-v0.1.15-1`: persona 0.1.15, and the migration in MC's release bundle.
4. **Migrate** on EC2: `sudo /opt/minimoi/scripts/mc_prod_db_migrate.sh rehearse`, then `… apply` (it backs up first).
5. **Mac:** `bash scripts/mc_host/install_supervision_sync.sh`. It prints only the token's SHA-256.
6. **EC2:** `sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh supervision on <sha256>`. This projects the bot
   token (root 0600, read-only in the supervisor), sets `MINIMOI_SUPERVISION=1` and the hash in `/opt/minimoi/.env`,
   starts the supervisor on the portal's tag and redeploys the portal alone.
7. **Claude Code hook** (Robert, since agents may not change their own settings): merge
   `scripts/agents/claude-stop-hook.settings.json` into `.claude/settings.json` in the shared checkout. AGENTS.md
   gets the section in `scripts/agents/STOP_LINE.md`.

## Check

- `sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh supervision status`: the container is healthy, and the
  log shows `check-in N` lines 15 minutes apart.
- Ask a test decision from any Claude Code session:
  `python3 scripts/agents/stop.py ask "Test decision: reply yes to prove the loop"`. It arrives on Telegram within
  about a minute. Reply "yes" to that message. `python3 scripts/agents/stop.py wait --key <key>` then exits with the
  receipt.
- The Mac sync log: `~/.minimoi/supervision/sync.log` (silent when there is nothing to carry).

## MC hands work to Claude Code or Codex on the Mac (delegation)

MC proposes delegated research (`minimoi_delegate_research`, agent `claude-code` or `codex`), or a build for Claude
Code (see "Builds" below). Robert confirms, and the
job is queued in prod's `guild.mc_delegations`. The Mac runner claims it through
`/internal/mc/v1/delegation-runner`, which is outbound HTTPS from the Mac; prod's database is never exposed. The
runner works in a fresh checkout of `main` (read-only for research) and returns the answer as the job's result note
in that Guild conversation.

- Limits: Claude Code research is capped at 2 USD per job. Codex runs on Robert's plan, research only, read-only
  sandbox, 30 minutes per job (Robert, 26 Oct: "30 minutes and we adjust if needed to be higher":
  `CODEX_DEADLINE_S` in `core/mc_delegation_dispatcher/relay.py`). One job at a time.
- Builds (#693; Robert's decisions of 27 Nov 2026). A build goes to Claude Code only, after Robert's yes to that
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
  5. Only when the runner was started with `--publish-repo` (the installer passes it): the runner pushes that one
     branch to GitHub and opens a draft pull request whose text states the job, the base commit, the start of the
     brief and the runner's own test result. A failed publish does not fail the job; the result says
     `not published: <code>`.
  6. The result note ends with fixed lines: branch, commit, changed yes/no, the test command with its exit code and
     last line, and the pull request link or why there is none. The patch stays on the Mac as before
     (`~/minimoi-runtime/runner-prod/artifacts/<task>.patch`), with the test record beside it (`<task>.tests`).
- The publish credential. The runner gets it at publish time, outside Claude Code, keeps it in memory for that one
  publish and writes it nowhere: not on a command line, not in git configuration, not in a log, a stage file, the
  result or an artifact. `--publish-credential` chooses the source:
  - `gh` (the default, for now): the Mac's existing GitHub login, read with `gh auth token`. That login can write to
    every repository Robert owns. The runner uses it for this one repository, this one branch and one draft pull
    request.
  - `keychain` (narrower, for later): a fine-grained token limited to `robertvanstedum/personal-ai-agents` with
    Contents: write and Pull requests: write, which Robert creates himself and stores with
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
- Codex runs with `--ignore-user-config`. The Mac user's configured model needs a newer CLI (26 Oct), and a
  delegated job should carry none of his settings or MCP servers anyway.
- Turn on, after this is on main:
  1. Mac: `bash scripts/mc_host/install_delegation_runner.sh`. It prints the token's SHA-256 and loads
     `ai.minimoi.delegation-runner.prod` from a bundle of `origin/main`.
  2. EC2: `sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh runner on <sha256>`.
  3. Check that the next check-in lists the runner, then ask MC for a small research job.
- The check-in shows every delegated job: running (agent, minutes), unclaimed after 5 min (no runner), silent
  after 5 min, or ended badly.
- Acceptance test: Robert asks MC to triage the open PRs (#282–#375). MC delegates one read-only review, follows it,
  and brings back close / merge / finish / investigate with one line each. It then proposes each close for his yes.
  Closing a PR needs the issues token to carry Pull requests: write (Robert's choice). Without it, MC proposes a
  comment and label instead.
- Off: `deploy_mc_container_ec2.sh runner off`; on the Mac,
  `launchctl bootout gui/$(id -u)/ai.minimoi.delegation-runner.prod`.

## Off and rollback

`sudo /opt/minimoi/scripts/deploy_mc_container_ec2.sh supervision off`: stops the supervisor, removes the token copy,
clears both keys and redeploys the portal. On the Mac: `launchctl bootout gui/$(id -u)/ai.minimoi.supervision-sync`.
The tables stay; nothing else depends on them.

## Limits (26 Oct)

- MC's own OpenClaw clock is not used. A scheduled OpenClaw turn has no live owner turn, so MiniMoi's tools refuse
  it (`core/mc_tools/service.py`, `_bind`). The supervisor is a plain process; MC carries the intent in the Guild chat.
- Nothing wakes a session that is waiting on CI or has gone quiet. Robert is told instead (see "The check-in").
  Some text still promises a nudge: the Stop hook's prompt, `scripts/agents/STOP_LINE.md`, `stop.py` and MC's persona
  0.1.16. That text, the unused nudge queue (`guild.supervision_nudges`) and the empty `nudges` field go in a later
  cleanup, once the Mac's sync is reinstalled. Changing the hook or the agents' scripts makes a full release.
- Codex has no Stop hook. It prints the line with `stop.py line --agent codex --session <thread id>`.
