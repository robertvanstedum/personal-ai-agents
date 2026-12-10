# Setting up the research executor on staging

Nothing here has been run on staging. Each staging step needs the owner's word.

`check` is the place to start, and to return to after each step. It changes nothing
and reports every point at once: `ok`, `blocked` (has to be solved) or `next` (a later
step). The installer refuses with a fixed code and leaves what was there.

## What must be there first

| What | Detail | Waits on |
|---|---|---|
| Memory | 1.5 GiB available: one run takes up to 1 GiB, the other services keep 512 MiB. The proxy below adds up to 96 MiB | owner: a larger machine, or services paused |
| Disk | 3 GiB free | owner: which unused images may go |
| Python 3.11 or later | The machine's own is 3.9. A virtual environment in `/opt/minimoi/executor/venv` with `psycopg2-binary` 2.9 and `jsonschema` 4 | owner: installing the package |
| Code | `core`, `services`, `domains`, `utils`, `contracts` and `docker` of one reviewed commit in `/opt/minimoi/executor`; the same folders without `docker` in `/opt/minimoi-host`, for the stream custodian | the release review |
| Docker | API 1.44 among the offered versions, BuildKit, systemd cgroups v2 | |
| Database | The migrations `check` lists, on a PostgreSQL version this runtime was tested on (`TESTED` in `readiness.py`, now 16 and 18) | owner: adding the tables |
| Journal | The board's existing task journal. Every folder above it belongs to root and only root can change it | who else uses those folders |
| Database role | `minimoi_executor`, with exactly the rights in `database_role.py`. `check` names every right that is missing or too much, and refuses an administrator's connection | owner: the list, then a password |
| Repository | A bare Git mirror holding the commit to read, on such a path too. Small: see below | |

The same ownership rule holds for both code trees and for every path below. Root makes
the folders; none may be changed by a group or by others, and none is a symbolic link.

Every call to the engine verifies the whole checkout again, up to seven times within a
quarter of a second. `register` measures this and refuses a repository with too many
files for the machine. On the development Mac the limit lies between 600 and 1,200 files,
depending on its load; staging is not measured. The main repository (over 5,000) does not
fit. Stay well below the limit: a repository near it can pass here and fail in a run.

## The database role

`$PY -m services.agent_executor_runtime.database_role` prints the statements and connects
to nothing. Run them as the database's administrator, after the migrations. The role then
exists but cannot sign in. The owner gives it a password with `\password minimoi_executor`
in `psql`, which sends only a hash, then runs `ALTER ROLE minimoi_executor LOGIN;` and
types the same password into `database.dsn`.

It reads and writes the board's work, issues the grant of an approved card and records an
enrollment. It cannot switch the board, activate an installation, enable a disabled seat,
lift a Stop, lengthen an existing session, revive a revoked credential, change the policy
or delete anything. Whoever holds this file can still invent work, grants and enrollments,
change any existing grant (what it allows, how often, until when) and bring a revoked one
back, so it stays with root and never reaches a worker.

## Files the operator puts in place

All in `/etc/minimoi/executor` (folder 0700, files 0400, root).

| File | Content |
|---|---|
| `executor.json` | From `executor.example.json`, every `null` filled in. `installation` (a name) and `restore_epoch` (a new UUID) are chosen here on a first installation; if the database already has them, exactly those. `principal` is the partnership worker's own `MINIMOI_MC_DELEGATION_PRINCIPAL`. `commit` is the full commit to read, `mirror` and `journal` the paths above, `worker_identity_ref` a label for this sign-in |
| `pins.json` | From `docker/agent-framework-pair/pins.required.json`: both base images as `name@sha256:...`, and the SHA-256 of the Claude binary and of each base's `/usr/local/bin/python3` |
| `authority.json`, `policy.json`, `policy-authority.json` | Copies of the board's own |
| `task-bindings.json` | Copy of the task service's bindings, with the admissions service's own (`REVIEWER_SETUP.md`) |
| `database.dsn` | The connection with the role above. The owner types the value |
| `switch-over.dsn` | Only for the switch-over: a connection with the role that owns these tables. The owner types the value; remove the file afterwards |

The base images must already be on the machine under exactly the pinned name, as
`docker image ls --digests` shows it; one brought in with `docker load` has no such name
and is refused. Nothing is pulled. They need Python 3.12 to 3.14 and no environment
beyond `PATH`, `LANG`, `LC_ALL`, `PYTHON_VERSION` and `PYTHON_SHA256`; an image that sets
`GPG_KEY` is refused. Inspect a base before choosing it.

## Once

Run as root in `/opt/minimoi/executor`, with `PY=/opt/minimoi/executor/venv/bin/python` and
`I="/opt/minimoi/executor/venv/bin/python -B -m services.agent_executor_runtime.executor_install"`
(`-B`: Python writes no cache files into the code tree).

| Step | Who | Command |
|---|---|---|
| See what is missing | installer | `$I check` |
| Copy the units without `reviewer` or `review` in their name to `/etc/systemd/system`, then start the two slices | installer | `systemctl daemon-reload && systemctl start minimoi-exec-cli.slice minimoi-exec-tools.slice` |
| Start the restricted way out, with the id of a local Master Craftsman image | installer, after the owner's word | `EXECUTOR_EGRESS_IMAGE=sha256:... docker compose -f docker/agent-framework-egress/compose.yml up -d` |
| State directories and an empty worker home | installer | `$I prepare` |
| Build both worker images, without a network | installer | `$I images <Claude binary>` |
| Sign in | **owner**, in an interactive session on the machine | `$I sign-in` |
| Register the checkout, the profile and the configuration. Note the printed digests | installer | `$I register` |
| Check the result | installer | `$I check`, then `/opt/minimoi/executor/venv/bin/python -m services.agent_executor_runtime validate` |

Every step can be repeated, also after an interruption. After a change to the code, the
images, the commit, a file above or the proxy, stop the controller and run `register`
again (`images` first when code or pins changed). Until then the executor keeps running
from its own copies of the earlier files, also when `register` is stopped or refuses. If
anything differs, `register` ends the current enrollment, and the reviewer must be
registered again too.

The worker reaches only `api.anthropic.com`, `claude.ai`, `platform.claude.com` and
`console.anthropic.com`, through a proxy on a network without a route out on which the
host has no address. Whether the sign-in needs another host is not known until it is
tried: a refusal is a decision about that list, never a reason for a wider network.
No credential is copied from anywhere, and the installer never opens the sign-in file.

## Switching the board over, once

`enroll` refuses until this is done. After it, only enrolled executors get work from this
board: every other runner connected to it is refused for good, also for building. The last
two steps cannot be undone.

First, all of these:

- `minimoi-portal`, `minimoi-supervisor` and `minimoi-partnership-worker` run a version
  that knows both markers, and none is ever put back to an older one. Nothing in the
  database stops a program that does not know them. The command looks inside each
  container and refuses an older one; it cannot see a program on another machine.
  Build whole images from one commit: `docker/Dockerfile.portal` for the portal and the
  supervisor, `docker/Dockerfile.cos-scheduler` for the scheduler, `minimoi-partnership-tasks`
  and the worker. Change these five together. A worker with the new
  `services/partnership_tasks` over an old store admits no card at all, also before the switch.
  Do not use `scripts/staging/beta_dev_deploy.py`: it lays single files over older images and
  brings the store to neither the supervisor nor the worker.
- Both database files, the journal, the principal and the environment are the ones the live
  services use. The command asks the portal, `minimoi-partnership-worker` and
  `minimoi-partnership-tasks`, inside their containers; the connection itself stays there.
- `minimoi-executor-admissions.service` runs (`REVIEWER_SETUP.md`, point 2), and its token is the
  drainer's in `task-bindings.json`. Nothing more of it can be tried before the first `enroll`.
- `$I check` reports only `ok`, and `next` on the line `board`. `blocked` there is refused.
- No work is open, and no approved card is on its way. The refusal names the card.

With `S="/opt/minimoi/executor/venv/bin/python -B -m services.agent_executor_runtime.switch_over"`,
in this order:

| Step | What it does | Can be undone |
|---|---|---|
| `$S installation` | Names this installation and its epoch in the database, active | only by hand in the database, while nothing uses it |
| `$S directory` | Every session needs a seat in the agent directory. Refuses while an old session is live | **no** |
| `$S dispatcher` | Only this installation's executors get the board's work | **no** |

Each is first a trial: it does everything in one transaction, takes it back and prints
what it found. For the last one that includes `runners_that_stop`: every other runner this
board has ever heard from. Show that to the owner. The same step with the printed code
keeps it, and refuses if anything printed has changed since. A step waits only a second for
a lock, so that the live services do not wait long behind it; on `LockNotAvailable` try again.

## For each task

The enrollment lasts under an hour, so do these together.

1. The task is a root task held by the seat in `executor.json` (`claude-code`).
2. `systemctl stop minimoi-executor-controller`
3. The independent check: `/opt/minimoi/executor/venv/bin/python -B -m services.agent_executor_observer.check research`.
   It starts both worker images as the runtime would, without the sign-in and without a
   model call, looks at them from outside and inside, and prints every point. It also
   compares the proxy and this host's code folders with what was registered, but not the
   virtual environment, compiled files, files beside those folders or the unit files. Only when all
   hold does it write `/etc/minimoi/executor/qualification-evidence.json`. That file is
   good for 20 minutes. Never write or change it by hand to get past a point that fails.
4. `$I enroll <task> /etc/minimoi/executor/qualification-evidence.json`
5. `/opt/minimoi/executor/venv/bin/python -m services.agent_executor_runtime validate`
6. `systemctl start minimoi-executor-controller` (starts the stream custodian and the
   watchdog too). Start, do not enable: after an hour there is nothing it may run.
7. The owner approves the card. The admissions service admits it, the controller runs it.

## Stopping and undoing

Stop the controller first and leave the watchdog and stream custodian running until no
worker container is left. If the controller reports `container_termination_unknown` and it
does not clear within a minute, a start was asked for and Docker shows no trace of it. Only
a reboot of the host settles that; the seat takes no work until then. After a reboot the controller puts the read-only mount of the
checkout back when it starts. Never delete the ownership store: the installer refuses to
recreate it, because it would forget launches still owed an end. The switch-over cannot be
undone; everything before it can be left in place, stopped, without effect.
