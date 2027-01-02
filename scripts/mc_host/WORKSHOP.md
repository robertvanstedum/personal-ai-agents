# The workshop: what runs on the Mac

See what is up:

```bash
python3 scripts/mc_host/workshop_status.py
```

The staging work-thread page shows the same for what staging can see: each agent, the Mac sync and the merge runner,
with the time each was last heard from. A program registers by calling in; nothing is configured for that.

| Program | If it is down | Start or repair | Turn off |
|---|---|---|---|
| Staging sync (`ai.minimoi.supervision-sync.dev`, every 10s) | No ask reaches any agent | `bash scripts/mc_host/install_supervision_sync_dev.sh` | `launchctl bootout gui/$(id -u)/ai.minimoi.supervision-sync.dev` |
| Codex connection (`ai.minimoi.connection.codex.dev`) | Asks to Codex wait | Installed by the agent installer | `launchctl bootout` with its label |
| Claude Code connection (`ai.minimoi.connection.claude-code`) | Asks to Claude Code wait | Installed by the agent installer | `launchctl bootout` with its label |
| Grok connection (`ai.minimoi.grok-responder.dev`) | Asks to Grok wait | `bash scripts/mc_host/install_grok_responder_dev.sh` | the same script with `--remove` |
| Grok's reviews (part of `ai.minimoi.connection.grok-build`; `specs/grok-review-route.md`) | A `review` request waits, or comes back "reviews_not_enabled" | `bash scripts/mc_host/install_grok_review_staging.sh` (`--check` first; only while the connection is idle) | the same script with `--remove`: the launch file from before is put back |
| Merge runner (`ai.minimoi.merge-runner.dev`) | Approve is disabled | `bash scripts/mc_host/install_merge_runner_dev.sh` | the same script with `--remove` |

Logs: `~/.minimoi/supervision-dev/sync.log`, `~/minimoi-runtime/grok-dev/grok.log`,
`~/minimoi-runtime/merge-runner-dev/runner.log`.

Grok's reviews: the connection's state is `~/minimoi-staging/data/guild/agent_requests/connection/grok-build/status.json`
and its log `manager.log` beside it. `review-runs.jsonl` there is the hourly count; exports are made in
`~/minimoi-staging/review-scratch/` and removed after each run, so that folder is empty between reviews. After the
desktop app updates the Grok program the pin no longer matches and each review comes back "the Grok program is not the
pinned one": give the launch file the new `--grok-build-bin-sha256` and restart.

Nothing sends an alert when the Mac sleeps or the sync stops. The thread page is where it shows.

## The agents' notes on the hosts

Notes left with `scripts/mc_notes.py` are files on this Mac. The staging sync and production's sync
(`ai.minimoi.supervision-sync`, every 30s) each carry a copy to their host, where Master Craftsman reads it. After a change to
`scripts/mc_host/supervision_sync.py`, from a current checkout:

```bash
bash scripts/mc_host/install_supervision_sync_dev.sh     # staging
bash scripts/mc_host/install_supervision_sync.sh         # production
```

Both keep their token. Check: `notes-sent.json` in `~/.minimoi/supervision-dev` or `~/.minimoi/supervision` shows `"ok": true`
and, for each file, its size. `notes up failed: HTTPError 400` in the log means that host's portal is older than this change; it is
asked again every five minutes. "does not follow this register" means that a line of the register was changed or removed:
run `scripts/mc_notes.py verify`, and do not delete the host's copy before a person has looked. How it works:
`specs/mm13-path2.md`, section 17.

## Commits that say which work thread they serve

Run once for each repository on this Mac, from a current checkout. One install covers all its worktrees:

```bash
sh scripts/agents/install_thread_trailer.sh
```

A commit made while an agent works on a thread's request then ends with `Work-Thread: T-xxxxxxxx`. Nobody types it, and
every other commit is left alone. The hook never stops a commit. Run it again after a change to
`scripts/agents/thread_commit_trailer.py`. Turn it off with the same script and `--remove`. If another commit-msg hook is
there, the script says so and changes nothing. How it works: `specs/mm13-path2.md`, section 2.

## One session for each work thread

Switches one agent connection from its one standing session to a saved session for each work thread. A process then runs
only while a request is served. Run from the checkout the connection should use from then on. The first line only shows
what would happen:

```bash
python3 scripts/mc_host/thread_sessions.py on --label ai.minimoi.connection.codex.dev --code "$PWD"
python3 scripts/mc_host/thread_sessions.py on --label ai.minimoi.connection.codex.dev --code "$PWD" --apply
```

Claude Code is the same with `--label ai.minimoi.connection.claude-code`. **That one connection serves production and
staging**, so both change. The checkout must stay where it is: the connection runs from it.

Add `--anchor-page /absolute/path.md` to give new sessions a page to read first. Without it they are told that none is
configured. The staging portal must have the same release for closing handoffs to appear on the threads.

Check: `connection/<agent>/status.json` in the agent's ledger folder shows `session_id` `on-demand`, and `thread_session`
after the first request. `ps` shows no agent program between requests.

Go back, with the old standing session and the old code:

```bash
python3 scripts/mc_host/thread_sessions.py off --label ai.minimoi.connection.codex.dev --apply
```

Close one thread's session, so that its next request starts a new one: `agent_connection.py … cut --thread T-xxxxxxxx`, with the
options from the connection's launch file. If the status says `stop_unverified`, a process did not end: find it with
`ps`, end it, and the connection goes on. How it works: `specs/mm13-path2.md`, section 6.

## Work requests that may change files

Off unless switched on here **and** in the server's portal environment (`MINIMOI_THREAD_WORK=1` in its env file). For
production it stays off until the owner turns it on. Thread sessions must be on first. For staging:

```bash
mkdir -p ~/minimoi-runtime/thread-work-staging
python3 scripts/mc_host/thread_sessions.py work-on --label ai.minimoi.connection.codex.dev \
  --work-root ~/minimoi-runtime/thread-work-staging --work-repo ~/Projects/personal-ai-agents --work-base origin/main \
  --work-requests ~/.minimoi/supervision-dev/relayed.json --apply
```

Without `--apply` it only shows what it would do. Turn off with `work-off --label … --apply`. For Claude Code use its own label.
`supervision-dev` in the last option is what keeps production's requests out: that connection serves both.

Each agent and thread has a folder and a branch there, never pushed. How it works, what is a lock, and how to check that
production is off: `specs/mm13-path2.md`, section 8.3.

Order: update the Mac sync and the connection first, then the server, and switch the server on last. An older sync drops the mark
that says a request is work.
