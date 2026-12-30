```
Initiative:   INIT-2026-0038 · MiniMoi product
Serves:       GitHub issue 1061
Purpose:      The planning writer repairs an incomplete copy of the planning repository by itself, and a health check that keeps failing reaches the owner
Departs:      None
Supersedes:   None
Status:       built, not yet proved on any host · Claude Code · 30 December 2026
```

# The planning health check repairs itself, and says when it cannot

**Intent.** The five-minute check of the planning repository failed on every run, on production from 29 December 22:03 UTC
and on staging from 17 December. The owner was not told. It has worked when a copy with a gap in its history is whole
again within two runs without anyone's hand, and when a check that fails for more than 15 minutes is told once.

## The fault

The writer keeps its own copy of the planning repository. The provisioning script cut that copy at one commit
(`--depth 1`) and left file contents out (`--filter=blob:none`). To find a receipt, the writer reads the whole history.

Later, a line of work older than the cut was merged. The copy then held a commit whose parent it did not hold, and
nothing marked the gap. Git stopped with `Could not read <commit>` and `Failed to traverse parents of commit <commit>`.
The check reported stage `refresh`, reason `git_failed`. A repair by hand on both hosts, which fetched the whole history
again, returned the check to `ok`.

Two things were established while building:

- **The credential was not the cause in the writer.** Every Git call of the configured writer carries it, and so does the
  fetch that Git starts by itself for a missing file. A test now holds that. Git 2.52, on which the tests run, does not
  try to fetch a missing *commit* at all. The refusal seen on the hosts probably came from running Git by hand, without
  the credential. That is not confirmed.
- **The ordinary fetch can meet the gap too.** Git compares the old tip with the new one, and that also reads history.

## The three fixes

### 1. The writer repairs its copy

| Situation | What happens |
| --- | --- |
| The health run meets a missing commit, in the fetch or in the search for a receipt | One repair, under the writer's lock: the branch's whole history is fetched again with the credential, without file contents, for at most 300 seconds. The call is then repeated once |
| The repair does not help | Reason `repair_failed`. No second attempt for 6 hours |
| A partner's request meets a missing commit | It is answered at once as unconfirmed. The next health run makes the repair |
| A request, or another health run, arrives during a repair | It is refused at once. A health run reports `repairing` |
| Git fails for another reason, such as a lost connection | `git_failed`, as before. No repair |

A request does not make the repair because the task service answers one request at a time and its callers wait 15 seconds.

The time and result of the last repair are in `minimoi-history-repair.json` in the copy's `.git` folder. Delete that file
to allow a new attempt before the 6 hours have passed. Git's own messages are read only to recognise the fault, and never
leave the writer.

The new reasons are `history_incomplete`, `repairing` and `repair_failed`. The `code` values did not change, because an older
host script refuses an unknown code but drops an unknown reason. The host script waits 420 seconds for the writer (it was 240).

New copies hold every commit. The provisioning script does not change a copy that exists.

### 2. A failure reaches the owner

`alert: not_needed` in the status file did not silence anything: the hourly watchdog reads only `alert: sent`. A failed run is
now written `not_sent`, which is what it means.

The four planning entries in `config/scheduled_jobs.json` have a new field, `failed_after_s: 900`:

| Time without a good run | Job health shows | Message |
| --- | --- | --- |
| Up to 15 minutes | yellow, "last run failed, tried again within minutes" | none |
| More than 15 minutes | red, "last run failed" | one for the incident, at the next hourly check |
| A good run follows | green | one, "recovered" |

Without the field, each failed run counted as a new condition, so a job that runs every five minutes was told again every hour.

**Not explained yet: why no message came.** By the earlier code, run against the same failures, production's watchdog sends one
message for each of the two jobs every hour. If the owner received none, the cause is on the host. Look, on production, at
`watchdog-state.json` and `planning-writer.json` in `/opt/minimoi/jobs`, at `/opt/minimoi/logs/jobs-watchdog.log`, and at the
timer unit's `MINIMOI_JOBS_ROOT`: it may write its status where the watchdog does not read. The new unit sets that folder.

Other jobs do not have the field and behave as before. Production's daily check repeats an open problem once a day, as before.

Staging's watchdog sends no messages. A staging failure is told by production's daily check, from staging's health report.

### 3. The host runs the shipped script

The deploy already shipped `planning_health.py` to `/opt/minimoi/jobs-tools`, and the parity check compared that file. The timer ran
another copy, in an operator's folder, which nothing compared. No script in the repository installed the timer.

- `install_host_watchdog.sh ec2|dev --planning-health` now installs it, running the shipped file.
- Production's daily parity check reports the unit while it runs any other copy.
- Staging's installer now copies the script with the other tools.

## After the release, on each host

Once per host, as root:

- **Staging:** `<release folder>/scripts/jobs/install_host_watchdog.sh dev --from <release folder>`, then
  `/opt/minimoi-staging/jobs-tools/scripts/jobs/install_host_watchdog.sh dev --planning-health`.
- **Production:** `/opt/minimoi/jobs-tools/scripts/jobs/install_host_watchdog.sh ec2 --planning-health`. The deploy has shipped the files.

Then start `minimoi-team-repository-health.service` once and read `planning-writer.json` in the jobs status folder. Until this is
done on production, the daily parity check sends a message that names the unit.

## Test on staging

Use a scratch copy, never the live one.

1. Clone the planning repository with `--depth 1 --filter=blob:none --no-checkout` into a scratch folder, with the writer's credential.
2. Make the gap: move `.git/shallow` out of the folder. `git log origin/main` must now fail with `Could not read`.
3. In the task-service container, run `reconcile()` on a configuration that names the scratch copy and has one pending
   operation in its `minimoi-planning-outcomes.json`. Expect `minimoi-history-repair.json` to say `ok`, and `git log` to work.
4. Delete the scratch copy.
5. For the alert, read `health-dev.json` after an hourly check. Do not break the live writer to test it.

## Rollback

- **Writer:** the earlier image. A repaired copy stays valid for it.
- **Timer:** put `minimoi-team-repository-health.service.replaced` and `.timer.replaced` back in `/etc/systemd/system`, then
  `systemctl daemon-reload`.
- **Alert:** remove `failed_after_s` from the four entries.
