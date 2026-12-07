# Setting up the reviewer seat on staging

Nothing here has been run on staging. Each staging step needs the owner's word.

## What must be there first

The reviewer is a second installation beside an installed research executor. It
reads the board, images, network, relay and policy from that installation's files.

1. The research executor is installed on this machine and `validate` passes. Its
   Python must be 3.10 or later, in `/opt/minimoi/executor/venv`. Both code trees,
   `/opt/minimoi/executor` and `/opt/minimoi-host` (the stream custodian), must be
   at a version that knows the `reviewer` argument.
2. `minimoi-executor-admissions.service` is installed and running. After the
   dispatcher cutover it admits approved cards; the partnership worker's container
   stops doing so by itself. Both must run this version or later before the cutover:
   an older container would refuse every approved card for good. It needs:
   - a drainer token of its own in `/etc/minimoi/executor-admissions.token` (root,
     0400), read once at start. Its binding goes in the first installation's
     `task_bindings`: seat `outbox-drainer`, origin `platform`, operation
     `outbox.record`, this principal and environment, and every data scope in use in
     both `scopes` and `read_scopes`. Cards of a scope it lacks are never seen;
   - in `task_bindings`, every binding the task service has ever used, kept up to
     date. The reviewer takes its copy at `enroll`;
   - the same card classes as the task service: update the executor's code tree
     before the task service gets a new class or version;
   - the dispatcher's migration 005, which also lets the database role
     `partnership_worker` read the cutover marker. A worker with another role name
     needs that `SELECT` granted by hand, or every card operation of it fails.
3. Two permanent cutovers: the dispatcher's (`JournalDispatcherScope.activate`) and
   the agent directory's (`AgentDirectory.activate_cutover`). They stop every
   ordinary dispatcher and unlinked session there, so running work must be finished
   first. No command performs them yet. `enroll` refuses until both are active.
   Settle approved cards and stop the partnership worker's container for the
   dispatcher's, then start it again. A card caught in between is not lost, but the
   owner must approve it again.
4. A way to issue the publisher's own credentials for the published task: author,
   test and `reviewer` role for the seat `claude-reviewer`. `enroll` issues only the
   credential that runs the review.
5. Room for two more containers of 512 MiB each while a review runs.

Until these hold, only the files and the sign-in can be prepared, and those still
need the first point.

## Once

Run as root in `/opt/minimoi/executor`, with `PY=/opt/minimoi/executor/venv/bin/python`.

| Step | Who | Command |
|---|---|---|
| Copy the five reviewer unit files to `/etc/systemd/system`, then start the two slices | installer | `systemctl daemon-reload && systemctl start minimoi-exec-review-cli.slice minimoi-exec-review-tools.slice` |
| Put `reviewer.example.json` at `/etc/minimoi/executor-reviewer/reviewer.json` (directory 0700, file 0400) and fill in `worker_identity_ref` with a label for this sign-in | installer | |
| Create the state directories and an empty worker home. `/var/lib/minimoi` must exist | installer | `$PY -m services.agent_executor_runtime.reviewer_install seat` |
| Sign in | **owner**, in an interactive session on the machine | `$PY -m services.agent_executor_runtime.reviewer_install sign-in` |
| Register the review profile. Note the printed digests | installer | `$PY -m services.agent_executor_runtime.reviewer_install register` |
| Add the printed `publisher_review_runner` values to the publisher's `review_runner`, with its `base_snapshots`, `minutes`, `cost_cap_usd` and `step_deadline_s`, and have that configuration approved | installer, owner | |

Every step can be repeated after an interruption. When the first installation gets new
images or settings, stop the reviewer's controller and run `register` again; the new
`profile_digest` also goes into the publisher's configuration.

The sign-in runs the pinned Claude binary in a throwaway container that sees only
the new home, on the executor's own restricted network. If that network refuses
the sign-in page, the allowlist needs a decision; do not use a wider network.
No credential is copied from anywhere. `worker_identity_ref` is a label: it keeps
the two sign-ins apart in the records and does not prove two accounts.

The seat is called `claude-reviewer`, not `claude-code`: the agent directory holds
one host and profile per seat, so sharing the name would end the author's session.

## For each review

The enrollment lasts under an hour, so do these together.

1. Create the review's own task: held by `claude-reviewer`, same lead as the
   published task. The published task's verifier must also be `claude-reviewer`.
   For the task to move on the board, the partnership worker's runner seats file
   needs a `claude-reviewer` entry.
2. An independent observer checks the installed runtime and writes the evidence file
   (private to root): `schema` `reviewer-qualification-evidence/1`, `runtime_digest`
   as printed by `register`, `observer`, `observed_at` with a time zone, `passed`.
   It may be at most 20 minutes old at `enroll`.
   Nothing produces this file yet. It must come from a real check, never be typed in
   to get past this step.
3. `systemctl stop minimoi-executor-reviewer-controller`
4. `$PY -m services.agent_executor_runtime.reviewer_install enroll <task> <evidence file>`
5. `$PY -m services.agent_executor_runtime validate reviewer`
6. `systemctl start minimoi-executor-reviewer-controller` (starts the stream
   custodian and the watchdog too). Start, do not enable: after an hour there is
   nothing it may run.
7. The publisher requests the review (`request_review`). The owner approves the card;
   an approval is used within about 14 minutes or must be given again. While the
   reviewer is not enrolled for that task, or its enrollment ends before the card's
   step deadline (30 minutes at most counts), the card waits and keeps its approval;
   the admissions service logs the reason under `held`.
8. When the card has finished, the publisher records the verdict (`record_review`).
   A refused or failed review has used its card: another needs a new review task.

## Stopping and undoing

Stop the controller first and leave the watchdog and stream custodian running until
no review container is left. A refused enroll leaves the earlier configuration in
place. Never delete the ownership store: the installer refuses to recreate it.
Signing out is `auth logout` in the same kind of container, by the owner.
