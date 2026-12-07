# Two-layer health checks: plan v0.1

28 Nov 2026 · Claude Code (workstream 3, side session) · built on PR #707 (Ops Wave 0a). **Code only. Nothing is deployed;
the release lead deploys on Robert's word.** The copy in the planning studio is
`operations/OPS-2026-11-28-solution-review-and-rvs-design/workstream-3-platform-operations/HEALTH_CHECKS_TWO_LAYER_PLAN_v0.1.md`.

## Why

On 28 Nov meaning search went live, and two gaps showed:

- The Vault canary (emit plus Ask check) had never been scheduled, and nothing noticed.
- The meaning seed was red for two nights, and nobody was told. PR #707 fixes that alerting.

**Robert's direction:**

- a **daily** check that everything is up;
- a **weekly** check that each route works (daily would be possible but isn't needed);
- the weekly result shows on MC's health board;
- the checks cover every route, from Curator to Mein Deutsch and Meu Portuguese, including chat → Vault.

**The release lead's rule:** the daily layer catches things that **stopped**. The weekly layer catches things that **ran but gave the wrong result**.

## How it fits the platform plan

It uses what is already there and adds nothing to the alert engine:

- **The registry.** `config/scheduled_jobs.json` lists scheduled jobs. The new file **`config/services.json`** is the services registry that the platform plan §9 asks for, and it lists the rest:
  - `probes`: one liveness probe per long-running service;
  - `routes`: one weekly functional check per user-facing route;
  - `required_jobs`: jobs that must be in the jobs registry.
- **Merged at load.** `core.jobs.registry.load` merges `services.json` in as ordinary jobs:
  - a `svc-<id>` job per probe;
  - an `fn-<id>` job per route;
  - a red placeholder for each required job that is missing from the registry.
- **What that gives for free.** The existing watchdog judges these jobs, and they appear in `health-<host>.json`. The #707 path carries them: hourly red alerts on production, a daily repeat while open, and a recovery message.
- **Fit with Wave 1.** When the Wave 1 exporter and Grafana arrive, they read the same status files and the same health report. Nothing here needs rework.

## Routes, daily probe and weekly check

The daily probe runs hourly with the watchdog. The weekly check runs Mondays from 16:00 UTC.

| Route | Daily: is it up? (`svc-*`) | Weekly: does it work? (`fn-*`) | Synthetic data |
|---|---|---|---|
| **Curator** | container `minimoi-curator`; `GET 127.0.0.1:8766/health`; job `curator-daily` (existing) | `curator_latest.json` briefing dated today or yesterday (UTC), and `GET /api/briefing` returns 200 | read only |
| **Mein Deutsch** | container; `GET :8767/health` | `/health` names `german`; `GET /api/personas` is non-empty | GETs only |
| **Meu Portuguese** | container; `GET :8770/health` | `/health` names `portuguese`; at least one source category returns articles from Postgres (an empty list can hide a DB error) | GETs only |
| **CoS chat** | `cos-bot`, `cos-agent-a`, `model-gateway`, `cos-scheduler`, `cos-board` containers | one model turn to CoS Agent A's `/v1/chat/completions` from inside `cos-scheduler` | fixed `[minimoi-synthetic-probe]` prompt; session user `probe-health:weekly`; the scheduler is bypassed, so nothing goes into CoS history and nothing is exported to the Vault |
| **MC chat** | portal (container plus `/health`), `mc-agent`, `mc-relay`, `mc-tools-door`, `mc-fetch`, `mc-egress` | one turn through the relay (`guild-mc:health-probe`, model `openclaw/mc-chat`) | fixed prompt; never sent through the portal, so no MC conversation exists for the Vault export |
| **Chat → Vault** | `vault-ask`, `vault-embedder` containers (their own health checks: `/v1/health` plus index files; embedder pin); jobs `vault-sync` (Mac) and `vault-apply` (EC2), existing | **day 1** (Mac, Sun 12:00 Chicago): `canary-emit` puts the fixed canary on the shelf. **Day 2** (prod, Mon): `route_check canary` in `vault-ask` must find it by keyword **and** by meaning. Keyword only is a fail | the canary only: fixed turns, `kind: canary`, left out of every ordinary query; it is emitted into a canary-only inbox, so no real inbox file is ever read |
| **MC Vault search** (`minimoi_vault_search`) | `vault-ask-mc` container | `route_check mc` in `vault-ask-mc`. The index must have `profile=mc`, the expected access rules (digest `108bab58c725…`: no limits, `docs/runbooks/mc_vault_search.md`), and not be keyword-only. A fixed neutral question must return hits labelled `meaning`. If the rules limit career material, a fixed career question must return no turn they drop | in-process search: no Ask query-log line; only counts leave the container |
| **Embedder** | `vault-embedder` container | `route_check embedder`: the pinned identity and one 768-wide embedding | one fixed text |
| **Guildhall and Records** | `guildhall-cos`, `guildhall-mc`, `partnership-tasks`, `partnership-worker`, `records` containers | in each Guildhall worker: a heartbeat file under 15 min old, plus Records `GET /api/v1/hosted-teammates` with the worker's own token | read-only housekeeping call |
| Platform | `postgres-ai-agents`, `system-bot` containers | (none) | |

**Required jobs** (red `not_registered` if they're missing from the registry):

- `canary-emit`
- `functional-weekly`
- `service-probes`
- `vault-sync`
- `vault-apply`
- `curator-daily`

## Rules

| Condition | Light | Alert (the #707 path) |
|---|---|---|
| A probe fails after 3 tries 10 s apart (not running, unhealthy, missing, wrong HTTP status) | red `failed` at once | Telegram within the hour; repeated daily while open; recovered when a probe answers again |
| Health check still `starting` | yellow `warn` | escalates after 24 h (#707) |
| No probe result for 3 h (the probe run itself stopped) | red `missed` | as red |
| Weekly route **fail** | red `failed` | as red |
| Weekly route **skip** (the check couldn't run, e.g. its code isn't deployed yet) | yellow `warn` after an earlier pass; red `no_success` if it has never passed | as yellow or red |
| Weekly result older than 8 days | red `missed`; the board shows **stale** | as red |
| No weekly result 8 days after `active_from` | red `never_ran`; the board shows **missing** | as red |
| A required job isn't in the registry | red `not_registered` | as red |
| `canary-emit` not installed on the Mac after 29 Nov + 8 days | red `never_ran` | as red (the Mac watchdog, and production's daily check through the pulled Mac report) |

## Schedule (no new production cron line)

**Hourly, production.** `host_watchdog.sh ec2 watch` already runs at `:07`. It now runs these in order:

1. `service_probes.py`
2. `functional_weekly.py`, which returns at once unless it is Monday after 16:00 UTC and its last run is a week old; if it is more than 8 days overdue, it catches up at once, on any day
3. the watchdog

**Day 1, Mac.** The new launchd job `com.vanstedum.minimoi-canary-emit` runs Sundays at 12:00 Chicago, which is 18:00 UTC, so the canary's UTC date is that Sunday. On Monday, production checks the last three UTC days.

**Deploy.** The host-scripts bundle was over AWS's SSM command limit once these tools were added. It now ships in two SSM commands (`"part": 2` covers the jobs tools); the deploy step and the parity tool were changed together.

## Visibility

- **The health file.** `health-<host>.json` lists every `svc-*` and `fn-*` item beside the jobs, plus a new `layers` block:
  - `liveness`: up, total, and which are down;
  - `functional`: per route, the result (pass, fail, skip, stale or missing), the light, when it was checked and its age.
- **MC's health board.** `minimoi_portal/guild_ui/jobs_health.py` is the block MC reads each turn. It now adds:
  - "Up (ec2): 27 of 28 services answering; down: …";
  - "Weekly functional check (ec2; stale over 8 days or missing is red): mc-chat FAIL (2 h ago); chat-vault pass (2 h ago); …".
- **Problem lines.** Red routes and services also appear in the "needs action" lines, as before.

## Regression in CI

`tests/jobs/test_route_e2e.py` runs on a temp tree with a stub embedder:

- **Canary end to end.** Mac emit through the canary-only inbox, the real Vault sync over `file://`, production apply, a meaning index, then `route_check canary` passes. A keyword-only index fails.
- **No mixing.** Real records are untouched, the real inbox is never read, ordinary Asks never see the canary, and no query-log line is written.
- **MC index.** A filtered meaning index passes; unfiltered, keyword-only and missing indexes fail.
- **Embedder.** The pin is checked.

`tests/jobs/test_two_layer_health.py` covers:

- the probe codes, retries and status files;
- watchdog alerts and recovery;
- stale or missing weekly results reading red;
- `not_registered` reading red, alerted once, then recovered;
- that every prompt is synthetic and no history-writing path is used;
- MC's block showing both layers.

## Not covered (follow-ups)

1. **CoS scheduler loops** (`cos-loop-*`) still write no run record (`evidence: none`). They need the loop-heartbeat changeset that the platform plan defers.
2. **Telegram itself.** Neither the CoS bot's Telegram path nor the Curator's Telegram delivery is exercised end to end. A real send would message Robert.
3. **The portal's MC turn API** (`/api/mc/turns`) needs an owner session, and `/api/mc/private` is refused while the turn ledger is on. The MC check uses the relay instead. The real `minimoi_vault_search` HTTP call (portal → vault-ask-mc with MC's token) isn't made either, because it would log the query; the check reads the same index in-process.
4. **Dev (staging) and the Mac's own services** have no probes; only production (`ec2`) does.
5. **Optional containers** (`supervisor`, `runtime-witness`, `helper-ea`, `helper-apprentice`) aren't probed. Add them when they're meant to run in production.
6. **Records and partnership containers are assumed to run in production.** If one is meant to be off, set `"enabled": false` on its probe.
7. **An external probe** of `https://minimoi.ai` (register C1) needs a host outside AWS (Wave 0b or 1).
8. **Possible bug, found in passing:** `core/mc_tools/vault_search.py` treats `overview` as meaning-off, but search emits `period_overview`, so a date-only MC query reports `meaning: unavailable`.

## What the release lead does (on Robert's word)

1. Merge after #707, then deploy. The deploy ships the jobs tools in two parts; the next hourly watch probes every service.
2. Install the Mac launchd job `com.vanstedum.minimoi-canary-emit`. Without it, `canary-emit` goes red on 7 Dec and `fn-chat-vault` fails.
3. The first weekly run is the first Monday after deploy, from 16:00 UTC. To run it by hand: `python3 /opt/minimoi/jobs-tools/scripts/jobs/functional_weekly.py --force` (as root, with the env from `host_watchdog.sh`).
4. `route_check` reaches the Vault Ask containers with the next portal image. Until then, those three routes read `skip check_not_deployed`.
