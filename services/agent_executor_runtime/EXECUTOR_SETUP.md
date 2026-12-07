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
| Database | The migrations `check` lists, on a PostgreSQL version this runtime was tested on (`TESTED` in `readiness.py`, now 16) | tests on the version staging runs, then the owner |
| Journal | The board's existing task journal. Every folder above it belongs to root and only root can change it | who else uses those folders |
| Database role | The connection the executor uses. `check` names tables it may not read; it does not test the rights to write, and no list of those exists yet | a decision on the role and its rights |
| Repository | A bare Git mirror holding the commit to read, on such a path too. Small: see below | |

The same ownership rule holds for both code trees and for every path below. Root makes
the folders; none may be changed by a group or by others, and none is a symbolic link.

Every call to the engine verifies the whole checkout again, up to seven times within a
quarter of a second. `register` measures this and refuses a repository with too many
files for the machine. On the development Mac the limit lies between 600 and 1,200 files,
depending on its load; staging is not measured. The main repository (over 5,000) does not
fit. Stay well below the limit: a repository near it can pass here and fail in a run.

Two things have no command yet, and `enroll` waits for both:

- initializing and activating the installation in the database, and the two permanent
  cutovers (`REVIEWER_SETUP.md` describes them and the admissions service they need);
- the qualification evidence: an independent observer's check of exactly this runtime.

## Files the operator puts in place

All in `/etc/minimoi/executor` (folder 0700, files 0400, root).

| File | Content |
|---|---|
| `executor.json` | From `executor.example.json`, every `null` filled in. `installation` and `restore_epoch` as in the database, `commit` the full commit to read, `mirror` and `journal` the paths above, `worker_identity_ref` a label for this sign-in |
| `pins.json` | From `docker/agent-framework-pair/pins.required.json`: both base images as `name@sha256:...`, and the SHA-256 of the Claude binary and of each base's `/usr/local/bin/python3` |
| `authority.json`, `policy.json`, `policy-authority.json` | Copies of the board's own |
| `task-bindings.json` | Copy of the task service's bindings, with the admissions service's own (`REVIEWER_SETUP.md`) |
| `database.dsn` | The executor's own database connection. The owner types the value |

The base images must already be on the machine under exactly the pinned name, as
`docker image ls --digests` shows it; one brought in with `docker load` has no such name
and is refused. Nothing is pulled. They need Python 3.12 to 3.14 and no environment
beyond `PATH`, `LANG`, `LC_ALL`, `PYTHON_VERSION` and `PYTHON_SHA256`; an image that sets
`GPG_KEY` is refused. Inspect a base before choosing it.

## Once

Run as root in `/opt/minimoi/executor`, with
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

## For each task

The enrollment lasts under an hour, so do these together.

1. The task is a root task held by the seat in `executor.json` (`claude-code`).
2. The independent observer writes the evidence file (private to root): `schema`
   `executor-qualification-evidence/1`, `runtime_digest` as printed by `register`,
   `observer`, `observed_at` with a time zone, `passed`. It may be at most 20 minutes
   old. It must come from a real check, never be typed in to get past this step.
3. `systemctl stop minimoi-executor-controller`
4. `$I enroll <task> <evidence file>`
5. `/opt/minimoi/executor/venv/bin/python -m services.agent_executor_runtime validate`
6. `systemctl start minimoi-executor-controller` (starts the stream custodian and the
   watchdog too). Start, do not enable: after an hour there is nothing it may run.
7. The owner approves the card. The admissions service admits it, the controller runs it.

## Stopping and undoing

Stop the controller first and leave the watchdog and stream custodian running until no
worker container is left. After a reboot the controller puts the read-only mount of the
checkout back when it starts. Never delete the ownership store: the installer refuses to
recreate it, because it would forget launches still owed an end. The cutovers cannot be
undone; everything before them can be left in place, stopped, without effect.
