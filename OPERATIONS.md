# Operations: Mini-moi

[Download the formatted PDF](OPERATIONS.pdf)

This document describes how mini-moi is operated. It answers seven questions, in
this order:

1. Where does it run, and what runs there?
2. How does a change reach production, and how is it rolled back?
3. What is monitored, and who is told?
4. What is backed up, and how is it restored?
5. How are secrets handled?
6. How is an incident handled, and who decides?
7. What are the known limits?

Step-by-step commands for one service are in the runbooks under
`docs/runbooks/`. Design rationale belongs in
[`ARCHITECTURE.md`](ARCHITECTURE.md); this document is the operational view of
the same system.

Three rules hold throughout:

1. **Detect and escalate; the owner decides.** Monitoring and the partners
   report problems and may propose a fix. They do not decide on one. A restart,
   rollback or restore is the owner's decision, with two mechanical exceptions
   described under Who decides. A coding agent may carry out what the owner has
   decided.
2. **Production changes only on the owner's word,** as change control lead, for an exact reviewed
   commit. Agents prepare, test and review, and a coding agent may carry out a
   release the owner has approved. No agent approves its own change.
3. **Verified means outcomes, not schedules.** A job counts as working when its
   last result is good and fresh, not because a timer exists.

---

## Environments and what runs where

### Three places

Mini-moi runs in three places, each with one role.

| Location | Role | Reached at |
|---|---|---|
| Production host (AWS EC2, us-east-1; 100 GiB root volume) | Live traffic, all domains, both partners, the Vault's served copy, scheduled jobs | `minimoi.ai` |
| Dev host (a second, smaller EC2 instance) | Where a change is verified before release; runs the production stack with test settings | `dev.minimoi.ai` |
| Owner workstation (Mac) | Captures build conversations into the Vault and holds its source shelf; runs signed-off build work; can run connectors for external agents | not public |

![Runtime topology](docs/figures/release-1.2/T1-topology.png)

*Runtime topology: mini-moi across cloud and devices. The same figure appears in the Architecture.*

Public traffic reaches production through Cloudflare to nginx on the host, and
from nginx to the portal. Every container port binds to `127.0.0.1`; no
application container is exposed to the internet. The portal authenticates the
session and forwards a trusted identity to the service behind it.

The Dev host runs the same compose files under `/opt/minimoi-staging` with
`MINIMOI_ROLE=standby`, which turns off bots, production schedules and alerts.
The setting's name is historical; the Dev host is not a standby either.
Production scripts refuse to run on a host that has that folder. The workstation
is not a standby for production: if the production host is lost, recovery is a
rebuild from backups (see Restore).

### Production services

Production is five Docker Compose projects on one host. The main project is
layered: a base file that is always on, and optional layers that are switched on
by placing their file on the host. A release refreshes only the layers already
present, so switching a layer on is a deliberate operator act.

| Project | What it holds | Released by |
|---|---|---|
| `minimoi` | Portal, learning domains, database, CoS, model gateway, Vault services, Release 1.2 layer | Push to `main` |
| `minimoi-mc` | The Master Craftsman runtime and its four guard services | Tag `mc-agent-v*` |
| `minimoi-guildhall-production` | The two meeting workers | Switched on once by the operator, on the owner's word; then refreshed on each release |
| `minimoi-records-production` | The Records backend for Guildhall | Switched on with the workers; then refreshed on each release |
| `iotconnect` | IoT Connect, the first reference demo from the Prototype Lab, which belongs to MC: a proof of concept of a platform for Internet of Things (IoT) connectivity services. It has its own containers and database, so the prototype stays isolated and portable | Tag `iotconnect-v*` |

#### Main project, always on

| Container | Port (localhost) | Purpose |
|---|---|---|
| `minimoi-portal` | 5001 | Sign-in, routing, the Guild and CoS pages |
| `minimoi-curator` | 8766 | Curator |
| `minimoi-german` | 8767 | Mein Deutsch |
| `minimoi-portuguese` | 8770 | Meu Português |
| `postgres-ai-agents` | 5432 | PostgreSQL: `personal_agents` and the gateway's key database |
| `minimoi-cos-scheduler` | 8769 | CoS backend and its in-process scheduler |
| `minimoi-cos-agent-a` | internal | The CoS agent runtime (OpenClaw), memory-capped |
| `minimoi-model-gateway` | internal | LiteLLM: metering, capped keys, receipts |
| `minimoi-cos-bot` | none | Telegram adapter for CoS |
| `minimoi-system-bot` | none | Telegram adapter for system and German commands |

#### Main project, optional layers

| Container | Switched on with | Purpose |
|---|---|---|
| `minimoi-vault-ask` | Vault profile | Vault search for CoS (full index) |
| `minimoi-vault-ask-mc` | Vault profile | Vault search for MC (career records and CoS conversations left out) |
| `minimoi-vault-embedder` | Vault profile | Local embedding model, pinned by digest |
| `minimoi-supervisor` | Supervisor profile | Carries build decisions to the owner and answers back |
| `minimoi-runtime-witness` | Runtime layer | Independent record of delegated-work runs |
| `minimoi-cos-board` | Release 1.2 layer | The CoS Board service |
| `minimoi-partnership-tasks`, `minimoi-partnership-worker` | Release 1.2 layer | Tasks passed between the partners |
| `minimoi-helper-apprentice`, `minimoi-helper-ea` | Helpers flag | The two helper seats |
| `minimoi-planning-egress` | Planning-writer layer | GitHub-only proxy for filing initiatives |

#### Master Craftsman, Guildhall and Records

| Container | Purpose |
|---|---|
| `minimoi-mc-agent` | The MC agent runtime (OpenClaw), memory-capped |
| `minimoi-mc-relay` | The portal's only door to MC |
| `minimoi-mc-egress` | Outbound proxy limited to model providers |
| `minimoi-mc-tools-door` | Forwards MC's tool calls to the portal's policy check and the gateway |
| `minimoi-mc-fetch` | Bounded web fetch |
| `minimoi-guildhall-cos`, `minimoi-guildhall-mc` | The partners' meeting workers |
| `minimoi-records` | Records backend; does not restart on its own |

None of these publish a port. The agent runtimes hold no provider keys and
cannot reach the instance's metadata service: a host firewall rule blocks it and
is reinstalled on every release.

#### On the host, outside Docker

- **nginx:** reverse proxy in front of the portal. `systemctl status nginx`.
- **cloudflared:** the tunnel that carries public traffic. A stopped tunnel
  shows as Cloudflare error 1033 even when every container is healthy.
- **cron:** the root crontab, the `ec2-user` crontab and files under
  `/etc/cron.d`. A container-only view misses this layer (see Scheduled jobs).
- **Settings outside the repository:** `/etc/minimoi/` holds the activation
  flags and the Records binding; root-only files on the host hold
  the rendered runtime settings.

### Scheduled jobs

The full schedule is the registry in `config/scheduled_jobs.json`. Jobs run in
four places; checking one of them misses the rest.

#### Production host

| Where | When | Job |
|---|---|---|
| root crontab | 02:00 UTC daily | Local backup |
| root crontab | 03:00 UTC daily | Backup to S3 |
| root crontab | 04:00 UTC Sunday | Backup copy to Dropbox |
| root crontab | 05:20 UTC daily | Host-script parity check |
| root crontab | Hourly | German reading refresh; runs once a day inside its window, retries until it succeeds |
| root crontab | Every 5 minutes | MC's read of GitHub activity |
| root crontab | Every 15 minutes | Vault apply: installs batches from the workstation |
| root crontab | Every 15 minutes, overnight | Vault meaning-index seed |
| root crontab | Every 15 minutes | MC's filtered Vault index |
| root crontab | Every 2 hours | Export of MC and CoS conversations to the workstation |
| `/etc/cron.d` | Hourly | Watchdog: pull reports, probe, judge, alert |
| `/etc/cron.d` | Daily, morning | Health report and the helper's daily note |
| `/etc/cron.d` | Every 5 minutes | Read-only mirror of the planning repository |
| `/etc/cron.d` | Daily, early morning | MC's repository refresh and judgment collection |
| `ec2-user` crontab | Hourly | Curator briefing; runs once a day |
| `ec2-user` crontab | Hourly | Curator observations; waits for the briefing, once a day |

The Curator wrapper is gated three ways: it exits unless the host's role is
production, it runs only inside its daily window, and a delivery ledger records
whether the day's briefing was generated, held or delivered. A failed scoring
run stops before anything is sent.

Most of these are reinstalled on every release. The Vault lines are installed by
hand from their runbooks.

#### In the CoS backend

`minimoi-cos-scheduler` runs its own in-process scheduler:

| Job | Schedule |
|---|---|
| Reminders due | Every minute |
| Host health check | Every 30 minutes |
| Guest-access reminder | Hourly |
| Build-discipline check | Daily |
| Gateway cost checkpoint | Daily |
| German watch, Curator watch | Weekly |
| Novelty watch | Twice a month |

Jobs run by the host's own timers are listed separately above.

#### Dev host

systemd timers: the watchdog (alerts off), a daily health report, a daily
backup to S3 at 04:40 America/Chicago, the planning mirror, a Vault feed, and
an automatic acceptance run.

#### Workstation

| Job | When |
|---|---|
| Vault capture | Nightly |
| Vault index | Nightly |
| Vault backup to S3 | Nightly |
| Vault sync to production; pull of partner conversations | Every 2 hours |
| Watchdog | Daily |
| Delegation runner | Always on; takes one signed-off job at a time |
| Supervision sync | Every 30 seconds |

After a restart, check that these launchd jobs are loaded. The Docker runtime
on the workstation does not start on its own.

---

## How a change reaches production, and how it is rolled back

### How work is tracked

Work is held at three levels.

| Level | What it is | Where it lives |
|---|---|---|
| Initiative | A direction and the outcome wanted | Planning Studio; listed in the roadmap |
| Build log item | One feature under an initiative, with its spec, built and released | Build log |
| Issue | A task or a defect | Issue tracker |

The relation is that of epic, story and task. Initiatives and Build log items
use the same statuses: idea, backlog, design, spec ready, in build, done,
deferred, cancelled and superseded. Each Build log item names its initiative.
An item at either level is done when its outcome is confirmed in production.

### The path to production

1. A change is developed on a branch, reviewed, and verified on the Dev host.
2. The owner approves the exact commit and merges it to `main`.
3. The push runs the pipeline: classify, then test and build in parallel, then
   deploy. One production deploy runs at a time; later pushes queue.
4. Commands reach the host through AWS Systems Manager. The pipeline uses no SSH.

The Dev host is where a change is checked, but it is not an automated gate: the
pipeline does not pass through it. The gate is the owner's approval of the
reviewed commit.

### Emergency changes

An urgent fix can go to the hosts ahead of the pipeline, on the owner's explicit
word for that one change.

- The change is still reviewed, and its commit is merged to `main` with a marker
  that keeps the pipeline from running.
- It is applied to the Dev host and then to production as an overlay on the
  running images, for the affected services only.
- Targeted tests and checks on each host take the place of the full pipeline
  run.
- Whoever applies it confirms on each host that the installed source matches the
  approved commit, that the services not being changed kept running, and that
  the previous images are kept as the way back.
- The record of the change says why the urgent path was used, what was checked
  and what was not. The next normal release from `main` carries the same source.

Each use needs its own approval; one emergency change does not authorize the
next.

### Release classes

The pipeline classifies each push by the paths it touches, compared with the
last push that deployed successfully.

| Class | When | Effect |
|---|---|---|
| Documents | Only documentation, tests and other release-neutral paths | Design documents and specs are synced; nothing is built or restarted |
| Host | Only host scripts or the job tools | Host scripts are installed; no image, no restart |
| Guildhall | Only Guildhall files | The meeting workers are refreshed; nothing else restarts |
| Domain | Paths that map to known services | Only those services are built and recreated |
| Full | Shared code, an unknown path, or a manual run | All nine application services |

Classification fails safe: anything ambiguous is a full release. A change to
the base compose file restarts only the services whose definition changed.

### What a release does

- **Before any change:** preflight checks on the portal's auth files, the
  activation flags, the Records binding and the layered configuration. The CoS
  runtime's volumes and Curator's state are snapshotted.
- **Change:** pull the images for the selected services and recreate only
  those. Images are tagged with the commit and stored in ECR.
- **After:** each service must be running its exact image tag; health is
  checked for the gateway, the CoS runtime, the portal, the domains and the CoS
  backend; Curator's mounts and the Vault services are checked. Unused images
  are pruned only after all of that passes.
- **Record:** the release writes a production delivery record with its history,
  and a notice is sent by Telegram.

Each release also syncs secrets from the parameter store, reinstalls the host
scripts and their cron files, and checks that the scripts on the host match the
commit. A daily parity check repeats that comparison and reports drift.

Tests that gate a release are a focused set chosen from the changed paths, plus
a fixed set of guard tests. The whole suite runs nightly and files an issue on
failure; it deploys nothing.

### Separate release paths

- **Master Craftsman** is released only by a version tag, never by a push to
  `main`. The pipeline builds the image, proves it refuses a provider key, and
  deploys it. Database migration, policy sign-off and the switch are separate
  operator steps. A new policy revision blocks every MC tool until the owner
  signs it off; the sign-off records the owner's exact words against the
  policy's digest. Every main release warns if the MC image is behind.
- **The Vault embedder and the meeting-worker image** are built on demand and
  consumed by digest.
- **Guildhall and Records** are started and stopped by hand with an explicit
  approval flag. A release refreshes them only where they are already on, and
  reports whether the refresh applied, was skipped, or was rolled back.

### Operating the partners

Some changes are made by command on the host and need no release.

#### Model routes and cost

There are two layers.

- **The gateway's model map** says which model a role uses. It is part of the
  gateway's image, so changing it is a reviewed change that redeploys only the
  gateway.
- **The route catalogue** says which route a task takes. Its default is a file
  in the repository and changes by a reviewed release. A host can be given its
  own copy; the operator replaces that file by command, on the owner's word.
  The catalogue is read at the start of each turn, so the change needs no
  restart.

Where a route is set to use a model plan first, a turn that hits the plan's
limit switches once to the metered route under the agent's capped key, and
the answer says so. It switches only on a rate-limit, quota or sign-in error, and never after a tool
may have started. This is set per host and per agent.

To check a turn: the route it took is recorded with the conversation
(`routes.<agent>.last_turn`), including whether it switched. To check cost: each
capped key reports its spend, and the gateway's receipts are summarized by the
cost report and by CoS's daily checkpoint.

#### Chief of Staff

- **Restart:** use `cos_prod.sh`, which recreates only the runtime at its
  running tag and waits for health. Turns fail for about a minute. The platform
  then warms CoS up by itself.
- **Key:** `cos_prod.sh key <dollars>` sets the capped key. Running it
  again issues a new key and deletes the old one. `key off` is the exception
  to the capped-key rule: it puts the runtime back on the gateway's master key,
  which has no spend cap, and the retired key stays valid in the gateway. It is
  for getting CoS working again; set a new capped key afterwards.
- **Vault:** CoS searches it only when a question needs it. `cos_prod.sh status`
  shows whether it is connected; the CoS runbook says how to turn it off.
- **After a career-source update,** restart only the CoS backend.

#### Master Craftsman

- **Release:** by tag; see Separate release paths.
- **Policy:** `approve-policy` with the owner's words; MC's tools stay blocked
  until it is done.
- **Switches:** issue filing, notices, supervision and the delegation runner's
  door are each turned on or off by command.
- **Sign-in to a model plan** is the owner's step alone, through Session Manager.
- **Allow ten minutes** for an MC restart.

#### Delegated build work

A signed-off build job runs on the workstation, not in production. The runner
makes outbound connections only, takes one job at a time under a cost and time
limit. It builds the change and tests it, and returns one branch and a draft
pull request. The job itself merges and deploys nothing; its result goes to
Dev, or to production, only on the owner's approval. Production accepts a runner only after the operator registers
the fingerprint of its token.

#### Voice

The browser receives a short-lived credential from the provider the user chose
and connects directly; the server mints the credential and never carries the
audio. Sessions are time-limited, and a daily cap applies to paid speech.

### Rollback

Choose the smallest action that restores service, in this order.

1. **Redeploy the previous tag** for the affected services with the scoped
   release script. The previous image is pulled again from ECR. This is the
   default for a bad release: it changes no code.
2. **Revert the commit and push** when the code itself must come out. The
   revert rides the normal pipeline, so it takes a full pipeline run.
3. **Restore state** only when the release changed or damaged it. A revert restores code,
   not state: an agent runtime's volume or a database schema comes back from the
   snapshot taken before the release, or from a backup.

Some cases have their own answer.

| Situation | Action |
|---|---|
| The release fails partway | The script stops before pruning and restarts the service it had stopped |
| CoS runtime after a version change | Turn its capped key off first, then redeploy the previous tag for the runtime, the backend and the portal. If the runtime migrated its state, restore the volume snapshot taken before the release. CoS has no spend cap until a new capped key is set |
| MC misbehaving | Switch the Guild's chat partner back to the CoS runtime at any time; or redeploy an earlier approved MC tag. The switch is the arrangement used before MC had its own runtime: a stopgap that keeps Guild's chat answering, not a change of roles |
| Guildhall refresh failed | The refresh puts back what it changed and reports if it could not |

Do not recreate a service with a bare compose command against the base file. It
drops the optional layers and their settings. Use the scoped release script, or
the manual full-release script on the host, both of which apply the same
layering.

---

## What is monitored and who is told

### What is monitored

| Layer | What it does |
|---|---|
| Job and service watchdog | Judges every registered job and service green, yellow, red or unknown. The first place to look for health; its two known blind spots are under Known limits |
| Outside alarm | Each watchdog run sends a ping out to an outside service. If the pings stop, because the watchdog or the whole host has gone quiet, that service raises the alarm. It shows the host is alive; it does not show that the public site can be reached |
| Telegram | Delivers alerts. Delivery only; it never decides what is a problem |
| Sentry | Application errors with context, for the portal and the three learning domains |
| CoS health loop | An older in-process check of core containers, disk, memory and CPU every 30 minutes |
| Cost checkpoint | A daily read of the gateway's receipts against the cost policy |

**How the watchdog judges.** Every scheduled job on every host is listed in one
registry, with how often it should succeed. Services are listed beside it with
a liveness probe each.

| Light | Meaning |
|---|---|
| Red | Last run failed, is stuck, never ran, or has had no success within its window; a service is down or unhealthy |
| Yellow | Late, or reporting a warning |
| Green | Last result good and fresh |
| Unknown | Not yet due, or no evidence is collected for it |

A problem needs action when it is red, when a yellow has lasted a day, or when
the Dev host or the workstation has sent no report for three days. On production the watchdog runs hourly:
it pulls the Dev host's and the workstation's reports, probes the services,
judges, and alerts. A red item is sent once, then once more when it recovers. A
daily report repeats what is still open. Alerts carry a job name, a fixed code
and an age, never content.

**Weekly functional run.** Once a week the watchdog also exercises the real
routes with synthetic prompts: Vault search for both partners, the embedder, the
Curator briefing, both language domains, one CoS turn, one MC turn, Guildhall
and Records. A failure is red; a skipped check is yellow.

**Asking MC.** The owner can ask MC about a named job or a backup. MC answers
from the watchdog's reports: the last result, the last success and when the
report was checked, for a job that succeeded as well as one that failed. Stale
or missing evidence is reported as such.

**Build supervision** is separate from service monitoring. A small job on the
workstation carries an agent's stop or question up to production and the
owner's answer back down; the supervisor container tells the owner about failed
releases, stalled sessions and reviewed changes waiting to be merged.

### Who is told

| Event | Who is told, and how |
|---|---|
| A job or service turns red; a yellow lasts a day; the Dev host or the workstation sends no report for three days | The owner, by Telegram: once when it happens and once when it recovers. A daily report repeats what is still open |
| The watchdog or the whole host goes quiet | The outside service raises the alarm |
| A local or S3 backup fails | The owner, by Telegram |
| A release completes | A notice by Telegram, and a production delivery record |
| A release fails, a build session stalls, or a reviewed change waits to be merged | The owner, through the supervisor |
| An application error in the portal or a learning domain | Recorded in Sentry with its context |
| The nightly full test run fails | An issue is filed |
| Host scripts differ from the released commit | Reported by the daily parity check |
| Spend against the cost policy | Read daily by CoS's cost checkpoint |

Alerts say that something needs attention. They carry a job name, a code and an
age, never content.

---

## Backup and restore

### Where data lives

| Data | Location on the production host |
|---|---|
| Relational data, including rooms and the Board | PostgreSQL volume: `personal_agents` |
| Gateway keys and budgets | PostgreSQL: `litellm_keys` |
| Domain data: Curator, German, Portuguese, interests | `/opt/minimoi/data/` |
| Accounts and guests | `/opt/minimoi/auth/` |
| CoS: store, conversations, inbox, outbox, reminders, voice | `/opt/minimoi/cos/` and named volumes for the runtime's state and sign-in |
| MC: work, workshops, artifacts, repository copy | `/opt/minimoi/mc/` and four named volumes |
| Release 1.2 state and Guildhall journals | `/opt/minimoi/state/1-2/` |
| Records | `/opt/minimoi/state/records-production/` |
| The Vault's served copy and its indexes | `/opt/minimoi/vault/`, `/opt/minimoi/vault-mc/` |
| Gateway receipts | `/opt/minimoi/data/model_gateway_receipts.jsonl` |

All of it is on host paths or named volumes, so a release or a container
restart does not touch it.

### Backups

| Tier | What | Where | Kept |
|---|---|---|---|
| 1. Local, daily | Domain data, accounts, CoS stores and memory, gateway receipts, Release 1.2 state, the CoS runtime's two volumes, Records, and MC's stores and volumes. Accounts, CoS items, Records, MC's stores and all the volumes are sealed with encryption | `/opt/minimoi/backups/<date>/` | 14 days |
| 2. S3, daily | The day's local backup, Curator's preserved state, and encrypted dumps of both databases. The local backup is copied as it is: what is sealed locally stays sealed, and the backup does not encrypt the rest. The database dumps are encrypted before they leave the host | `s3://minimoi-backups/` | Never deleted; the bucket is versioned |
| 3. Dropbox, weekly | A copy of the day's local backup | Dropbox | Latest and weekly |
| Vault, nightly | The whole Vault source shelf, encrypted | S3, daily and monthly | Kept |
| Dev host, daily | The Dev stack, its volumes and databases | S3 | Kept |

Tiers 1 and 2 alert by Telegram when they fail, and so does the Vault backup.
The watchdog judges all of them, but see Known limits for the limits of that
check. The Vault's source shelf is on the workstation; production's copy is not
backed up because it is rebuilt from the shelf. MC's repository copy is not
backed up either: it is a clone.

### The Vault in operation

1. The workstation captures conversations and build sessions into the source shelf.
2. Every two hours it sends encrypted batches to S3. Heavy batches go overnight.
3. Production applies each batch to a new release of its copy, switches to it,
   and acknowledges.
4. The embedder builds the meaning index overnight. Meaning search serves from
   the last index that was completed and promoted.
5. Two indexes are served: the full one for CoS, and one for MC with career
   records and CoS conversations left out by a private rules file.
6. Partner conversations flow back: production exports them every two hours and
   the workstation pulls them into the source shelf.

Career sources follow a similar path: the workstation is canonical, publishes
an encrypted copy, and production applies it.

### Restore

| Loss | Recovery |
|---|---|
| A service's state after a bad release | The snapshot taken before that release |
| A database | The encrypted dump in S3; the restore command is in the S3 backup script |
| Sealed items or volumes | The seal tool restores them; it has a drill mode |
| Production's Vault copy | Reseed from the workstation's source shelf |
| The Vault source shelf | The encrypted S3 backup; the Vault backup tool has a drill mode |
| The whole host | Rebuild the instance, restore tiers 1 and 2, redeploy the current tag, reseed the Vault |

### Targets

The targets fit a platform with one host and one operator. Each table keeps
three things apart: the target, what is scheduled, and what has been shown to
work. A schedule is not proof that a backup can be restored.

**How much data can be lost**

| Data | Target | Scheduled | Shown to work |
|---|---|---|---|
| Domain data, accounts, CoS stores, Release 1.2 state | 24 hours | Daily, local and then S3 | A failed run is alerted by the backup script itself; no restore drill |
| Both databases | 24 hours | Daily encrypted dump to S3 | No restore from the S3 dump has been drilled |
| Records and MC's stores and volumes | 24 hours | Daily, local and then S3 | Added at the close of Release 1.2. Capture and encryption were checked by hand; a full scheduled run, the S3 copy and a restore have not yet been observed |
| The Vault source shelf | 24 hours | Nightly, encrypted, to S3 | Runs are alerted and judged; the drill is run by hand, not on a schedule |
| Production's Vault copy | None needed | Not backed up | It is rebuilt from the source shelf |

**How long a restore takes**

| Loss | Target | Shown to work |
|---|---|---|
| A bad release of one service | 30 minutes from the decision to roll back | Not timed |
| One database, or one service's state | 4 hours | Not timed |
| Production's Vault copy | The next morning: the meaning index rebuilds overnight | Not timed |
| The whole host | 2 days | A rebuild from a live copy was done once, untimed. A rebuild from the backups has not been done |

**Detection and drills**

| | Target | Shown to work |
|---|---|---|
| A failed job or service is alerted | Within 1 hour | The watchdog runs hourly. For the backups, rely on their own alert (see Known limits) |
| Production going silent is alerted | Within 2 hours | Depends on the outside alarm; not observed |
| One database restored from its backup as a drill | Every quarter | Not yet on a schedule; the tools have a drill mode |
| The whole stack stood up from a copy | Once a year | Done once |

No availability figure is set, and uptime is not measured.

The whole-stack exercise was the building of the Dev host: production was copied
to it and the stack stood up there. That proved the stack can be rebuilt on a new
host from a copy of production. It was not timed. A restore from the encrypted
backups is what the quarterly drill is for.

---

## How secrets are handled

Production secrets are held in a managed parameter store in the cloud account
and never enter git. Each release renders the values a service needs into
root-only files on the host. The workstation keeps its credentials in the
operating system's keychain; jobs read them at run time, so keys are not written
to files or job definitions.

The central store holds these kinds of secret:

- Model provider keys.
- The model gateway's own keys, its database password, and the CoS runtime's token.
- Keys for search and translation.
- Tokens for the Telegram bots. Alerts, sign-offs and notices each have their own.
- The email password, which the portal uses to send account mail. Sign-in links are sent separately, under the instance's role, with no stored key.
- The database connection.
- Repository tokens, each limited to one use: one files issues, one reads the planning repository.
- Monitoring addresses.

Three kinds of secret are generated on the host instead of stored centrally:

- **Capped gateway keys.** Each agent gets its own key from the gateway, with a
  monthly cap and a rate limit. The agent runtimes hold only these, never a
  provider key. CoS, MC's model use, MC's search, Guildhall discussion and the
  voice summary each have one.
- **MC's internal tokens,** which let its five containers talk to each other
  and to the portal.
- **Release 1.2 service keys,** written once by a setup script that requires an
  explicit approval flag.

Three rules follow from this:

- **An agent never holds a provider key.** It holds a capped key from the
  gateway, so a leak or a runaway loop is bounded by the cap. The exception is
  CoS after `key off`, which runs on the gateway's master key until a capped key
  is set again (see Operating the partners).
- **Tokens are scoped to one use.** The token that files issues cannot push code.
- **Do not print a secret value while diagnosing.** Confirm the parameter's name
  and version, then let the release's sync step render it.

---

## How an incident is handled and who decides

### Who decides

The owner decides every action on production. Monitoring and the partners
detect a problem, report it and can propose a fix. Neither acts on one. The
owner, or a coding agent on the owner's word, carries out the fix.

Two things happen without a decision, and both are mechanical. Docker restarts
a container that has exited; Records is the exception and stays down until it is
started by hand. A release that fails puts back what it had stopped or changed
(see Rollback). Releasing is the owner's decision; the pipeline and the release
scripts then carry it out.

### Order of response

1. **Read the watchdog first.** Its latest report says what is red and since
   when. One symptom in a browser does not.
2. **Check the host before the application:** instance status, memory and disk.
3. **Check the way in:** nginx and the tunnel.
4. **Then the containers,** then individual health endpoints and logs.
5. **Decide the smallest action:** a restart, a rollback or a restore, in that
   order. See Rollback and Restore.
6. **Confirm that the thing that failed works again,** from the public address
   when that was the symptom. Then check the watchdog, which sends one message
   when a red item recovers; it covers only the checks it runs.

```bash
sudo docker ps --format "table {{.Names}}\t{{.Status}}"
df -h / ; free -m ; sudo docker system df
systemctl status nginx cloudflared
curl -s http://localhost:5001/health      # portal
curl -s http://localhost:8766/health      # curator
curl -s http://localhost:8767/health      # german
curl -s http://localhost:8770/health      # portuguese
curl -s http://localhost:8769/health      # CoS backend
sudo docker inspect --format '{{.State.Health.Status}}' minimoi-model-gateway
sudo docker inspect --format '{{.State.Health.Status}}' minimoi-cos-agent-a
tail -20 /opt/minimoi/logs/jobs-watchdog.log  # the watchdog's latest judgment
```

For one partner, use its runbook: `cos_prod.sh status` and `audit` for CoS;
`deploy_mc_container_ec2.sh status` for MC; `guildhall_prod.sh status` for the
meeting workers.

### Rules that hold in an incident

- **A stopped tunnel looks like an outage.** It shows as Cloudflare error 1033
  even when every container is healthy. Check the tunnel before the containers.
- **When the host is exhausted, routine access can fail too.** A reboot from the
  cloud console may be the only path that works.
- **Start PostgreSQL before the model gateway.** The gateway will not start
  while its key database is down.
- **Never recreate a service with a bare compose command.** It drops the
  optional layers.
- **A revert restores code, not state.**
- **If MC misbehaves, switch the Guild's chat partner back to the CoS runtime
  first,** then investigate.
- **Allow for restart time.** CoS turns fail for about a minute after a restart;
  an MC restart takes up to ten minutes.
- **Do not print a secret value.**

### Access

- **Routine:** AWS Systems Manager, from the pipeline and from the operator's
  machine. Interactive steps that are the owner's alone, such as signing the
  agent runtimes in to a model plan, use Session Manager.
- **Break-glass:** the AWS console. When the host itself is exhausted, a console
  reboot may be the only path that works.

### Runbooks

| Runbook (`docs/runbooks/`) | Covers |
|---|---|
| `cos_prod.md` | Chief of Staff in production: status, restart, key, Vault switch |
| `mc_container_prod.md` | Master Craftsman's container: release, policy sign-off, switches |
| `model_routes_plan.md`, `model_tiers.md` | Model routes, plan and metered billing, switching tiers |
| `vault_meaning_search.md`, `mc_vault_search.md` | The Vault's meaning index and MC's filtered search |
| `private_data_and_career_sync.md` | Where private data lives and how it moves between hosts |
| `supervision.md` | Build supervision: check-ins and the owner's sign-offs |
| `dev_fast_update.md` | A small change to the Dev host |

The runbooks are per service. There is none per symptom yet (see Known limits).

---

## Known limits

Most of these gaps are to be closed under the roadmap's operations center
initiative: an always-on agent under Master Craftsman that watches production
and responds from runbooks, with one dashboard. That initiative will change
rule 1 on purpose; what stays the owner's decision will be set out when it does.

| Gap | Effect |
|---|---|
| Guildhall journals are backed up unsealed | They sit in plain form in the local tier |
| The Dropbox tier is not dependable and does not alert | Treat S3 as the only offsite copy |
| No outside check of the public address | A tunnel or nginx failure is not detected by monitoring. Services are probed on localhost, and the watchdog's outbound ping still gets through. The failure is noticed when the site is used |
| No memory or reachability alarm at the cloud level | Host exhaustion is detected from inside the host |
| The CoS backend's scheduler has no explicit timezone | Its clock times should not be relied on to the hour |
| The Vault's cron lines have no installer | A rebuilt host needs them added by hand |
| The watchdog can read a failed backup as healthy | It looks in the backup logs for a word the backup scripts do not write. The scripts' own Telegram alert is the signal to rely on |
| `key off` leaves CoS on the gateway's master key | No spend cap applies until a capped key is set again, and the retired key is not revoked |
| No single restore runbook; restore drills are not scheduled and no restore has been timed | The restore targets are not yet proven |
| The Dev host is not an automated gate | The gate is the owner's approval |
| Plan-first switching has not been exercised against a real plan limit | Its behavior at the limit is tested, not observed |
| The pipeline uses long-lived cloud keys | Replace with short-lived credentials |
| No break-glass administrator account | Sign-in recovery depends on the owner's own account |
| Runbooks are per service, none per symptom | First response relies on the order above and on the operator's knowledge |
| No single dashboard for the whole platform | Part of the operations center initiative; health is read from the watchdog's reports and from MC |
