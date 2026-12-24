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
| Merge runner (`ai.minimoi.merge-runner.dev`) | Approve is disabled | `bash scripts/mc_host/install_merge_runner_dev.sh` | the same script with `--remove` |

Logs: `~/.minimoi/supervision-dev/sync.log`, `~/minimoi-runtime/grok-dev/grok.log`,
`~/minimoi-runtime/merge-runner-dev/runner.log`.

Nothing sends an alert when the Mac sleeps or the sync stops. The thread page is where it shows.

## Commits that say which work thread they serve

Run once for each repository on this Mac, from a current checkout. One install covers all its worktrees:

```bash
sh scripts/agents/install_thread_trailer.sh
```

A commit made while an agent works on a thread's request then ends with `Work-Thread: T-xxxxxxxx`. Nobody types it, and
every other commit is left alone. The hook never stops a commit. Run it again after a change to
`scripts/agents/thread_commit_trailer.py`. Turn it off with the same script and `--remove`. If another commit-msg hook is
there, the script says so and changes nothing. How it works: `specs/mm13-path2.md`, section 2.
