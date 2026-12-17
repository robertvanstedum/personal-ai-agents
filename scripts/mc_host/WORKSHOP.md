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
