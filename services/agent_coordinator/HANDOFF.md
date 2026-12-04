# INIT-2026-0024 W7 coordinator foundation handoff

Component only; not full framework completion or deployment. Base:
`1369815890a1a1d84f12db082cfa285015d5a4e6`, isolated branch
`codex/init0024-coordinator`. Changes are confined to this new package;
local receipts/patch/digests are under `_working/lane-evidence`.
No AWS, live database, portal startup, provider, publisher or real-agent route
was activated. Existing policies, failed-work draft prohibition and deployed
fence-recovery files remain untouched. No commit, push or merge performed.

## Contract v1

`LeaseStore(connect, installation, environment, instance, session, lease_ms,
sql_timeout_ms)` owns only `agent_coordinator.duty_leases`. Apply
`sql/001_duty_leases.sql` explicitly with a migration role, before starting
processes. Runtime code never migrates. Installation/environment/duty form the
lease key. Instance identifies the supervised process; a fresh UUID session is
created by every `Coordinator` construction. Use two distinct instance names,
for example `coordinator-a` and `coordinator-b`, with the same installation,
environment and approved duty registry. Construct the coordinator inside each
process, never before forking. Never reuse a serialized coordinator after restart.

- `acquire(duty)` returns a `DutyToken` or `None` when already leased. Even the
  current holder must renew its exact token rather than reacquire it.
- `renew(token)` and `release(token)` reject an expired, foreign or superseded
  token with `LeaseLost`. Release expires the row, preserving the generation.
- Acquisition after expiry/release raises the generation. Rows must never be
  deleted/reset during normal operation. PostgreSQL `clock_timestamp()` is
  evaluated after the row lock, not using worker time or transaction-start time.
- `recover_once(token, handler, max_items=N)` locks the lease, validates the
  current session/generation/deadline, invokes the callback and revalidates
  before committing. A takeover waits for that transaction to finish. Exceptions,
  expired authority or an invalid callback count roll back all callback writes.
- The connection factory returns a NEW psycopg2 connection with autocommit off
  and bounded connection timeout. Store closes each connection. The callback
  receives the same transaction's cursor; it must not change its settings,
  commit, rollback, close it, mutate lease rows or open another write connection.

`Duty(name, recover_once, max_items=50, timeout_s=2)` defines one batch.
`Coordinator(..., duties=[...]).run(stop)` is the independent process entry
interface, with SIGINT/SIGTERM handling and release on orderly shutdown.
`tick(stop)` provides explicit status codes (`busy`, `ok`, `failed`, `timeout`,
`stopped`, `lease_lost`, `unavailable`). There is no activated default registry,
CLI configuration loader, portal import or listener. Connection factories and
callbacks must be importable/pickleable under multiprocessing `spawn`.

Every callback runs in a short-lived child. The parent enforces its wall budget
(including spawn), terminates then kills a stuck child, and confirms exit before
release. A child-side Unix SIGALRM deadline survives loss of the parent; an
orphan can remain alive for at most its callback budget after child entry under
normal OS scheduling. SQL lock/statement/idle-in-transaction timeouts bound
individual database waits. Batch timeout must be shorter than the lease; choose
lease headroom for spawn, SQL and commit. Serial batches can let later duties'
leases expire: that yields safe refusal/takeover, not permission to continue.
SIGKILL or DB outage releases by DB expiry; shutdown is not a false durable ack.

This is trusted embedded Python on Unix/macOS/Linux, not a security sandbox.
A handler must not change signal handlers, spawn descendants, do filesystem or
network effects, print secrets or deliberately bypass the cursor. Independent
child deadline does not protect against host/kernel failure. If containment
cannot be confirmed the token is discarded and left to expire, not explicitly
released. Connection factories must not hang beyond their declared timeout.
There is no Windows support claim, fleet supervision or installed systemd unit.

## Recover-once hook for job-start lane

Export an importable callable with this exact shape:

```python
def recover_once(cur, token, max_items: int) -> int:
    # Select at most max_items durable, still-recoverable start intents.
    # Validate intent/approval expiry, cancellation and the stable job identity.
    # Reconcile durable prior outcomes; persist state + audit + outbox atomically
    # using cur. Return number examined/processed, including held/refused items.
    return processed
```

This hook is called repeatedly, not once per job. Every logical intent needs its
own durable operation ID and idempotency/result record. A lost commit response,
restart or timeout must find that record on the next pass. No completed batch
in-memory state is recovery authority. A lease suppresses concurrent batches;
it does **not** make an arbitrary callback exactly once.

The direct hook is appropriate only if its mutations share this PostgreSQL
transaction. Do not blindly wrap an existing file/SQLite journal, HTTP method,
job launcher or independently committing store in this callback: the lease row
cannot fence those writes. For a separate store, persist a fenced dispatch intent
here and make the owning service atomically enforce an equivalent current
scope/session/generation plus logical operation identity before each mutation.
Retain the service's own job/approval authority and uncertainty reconciliation.
That adapter is pending cross-lane integration, not implemented by this package.

External effects must go through their existing authoritative receipt/outbox
service and target-side idempotency/reconciliation. No provider/model launch,
publication, Telegram send or subprocess job start belongs inside this callback.
Checking a token and then making an external call has a takeover race. Unknown
outcomes must be reconciled; do not blindly retry after lease expiry. A fencing
token is not authorization and cannot revive an expired approval or failed draft.

## Existing duty owners: source inventory, not deployed-state verification

| Duty | Existing source owner | Required integration work before activation |
|---|---|---|
| Telegram polling, check-ins and decision notification | `services/supervisor/main.py::Supervisor`, `main` | Keep the current sole poller until a fenced replacement and durable send receipts exist. Never enable two pollers by launching two full supervisors. |
| Runtime answers, outcomes, notices and drain | `Supervisor.runtime_tick` (`apply`, `tell_outcomes`, `close_closed`, `deliver`, `drain`) | Separate short transactional intents from external delivery; retire/fence old owner before moving a duty. |
| Partnership outbox, stale-card revocation, runner door | `services/partnership_tasks/worker.py::one_pass`, process file lock in `main` | Existing HTTP/file boundaries are not covered by this PG cursor. Preserve deployed typed-fence fix; add service-side fencing/idempotency before delegation. |
| Authority liveness, sweeper, snapshot watch | `core/mc_delegation_dispatcher/server.py::AuthorityLoops` | Adapt bounded DB work; snapshot filesystem publication requires its own fenced writer. Do not let a duty heartbeat falsely represent ingress health. |
| Standalone authority process lock/listener | `core/mc_delegation_runner/cli.py` authority startup | Retain listener semantics; extract duties without duplicating the host lock/door. |
| Job deadlines, recovery, inbox cleanup | `minimoi_portal/guild_ui/jobs.py::JobManager.tick`, `Ticker` | Job-start lane owns durable start recovery. Adapt using the hook above; disable/fence the portal ticker for any migrated duty. |
| Portal tool-admission epoch | `minimoi_portal/guild_ui/mc_tools_wiring.py`, `core/mc_tools/binding.py::start_portal_epoch` | EXCLUDE from coordinator startup. Two portals revoke each other's turns. No edits made here. |

The table records current code ownership, not proof that all switches are on in
staging. Notice delivery is not implemented here. The delayed sequence-commit
scenario (A allocates small sequence, B commits/consumes larger, then A commits)
remains PENDING; no cursor-loss or eventual-delivery proof is claimed.

## Integration sequence and gates

1. Review this exact patch and apply the additive migration to a disposable
   integration database. Grant runtime only schema usage and table SELECT,
   INSERT, UPDATE; do not grant deletion/DDL. Credentials remain outside executors.
   Scope keys are trusted configuration, not an authenticated multi-tenant API.
2. Add only qualified transaction-only callbacks, with explicit batch, SQL,
   connection and lease bounds. Add durable operation identities/audit/outbox
   records in each owning lane. Retain pending/uncertain states on failure.
3. Observe and drain each existing owner, then fence/disable it before switching
   that duty. A new lease cannot exclude an old writer that never consults it.
4. Launch two separately supervised coordinator main processes, each constructed
   inside its own process. Do not call portal application factories or startup
   bindings. Do not duplicate listeners or alter closed provider/publisher policy.
5. Independently verify actual staging topology, ingress unaffected by crashes,
   migrated-duty recovery and late-result/effect fences. Complete Claude Code's
   final E2E against the exact integrated candidate; Robert owns release approval.
6. Roll back by stopping/draining both coordinators before reverting any migrated
   duties. Preserve lease rows/generations; don't drop schema to revive tokens.
   Backup/restore epoch and old-writer fencing remain W11 integration obligations.

There is no enterprise dependency or license-server call: implementation uses
Python standard library and the existing psycopg2/PostgreSQL path. Complete
installation/license/artifact audits remain first-release gates. Shared DB/host,
portal ingress and actual agent/provider failure remain outside this component.
Two coordinator processes prove neither whole-system HA nor real-agent failover.

## Verification and evidence

Run from this worktree (existing root venv; no installations):

```sh
/Users/vanstedum/Projects/personal-ai-agents/venv/bin/python \
  /Users/vanstedum/Projects/personal-ai-agents/_working/tools/heavy_job.py coordinator postgres -- \
  /Users/vanstedum/Projects/personal-ai-agents/venv/bin/python \
  services/agent_coordinator/tests/run_postgres_fixture.py \
  --postgres-bin /opt/homebrew/opt/postgresql@16/bin
```

The fixture creates native PostgreSQL 16 with a private Unix socket, rejects TCP,
sets an isolated HOME/environment, checks synthetic database identity and removes
its data only after confirmed shutdown. No live DSN is read. On macOS the sandbox
initially blocked `shmget`; the same guarded command ran successfully with native
shared-memory permission. Initial 13-test run and post-review 15-test run passed;
final run: **16 passed, 0 failed, 0 skipped in 7.77 seconds** on PostgreSQL
16.15, Python 3.14.6, psycopg2 2.9.12 and pytest 9.1.1. Fixture shutdown and
removal are confirmed in `fixture.json`; hashes are recorded in lane evidence.

Coverage includes two independent duty processes, competing first insert,
owner SIGKILL/takeover, active-callback parent SIGKILL, child wall timeout,
shutdown during a confirmed active callback, stale-token renewal/release/write
refusal, expiry during a transaction, scope/session restart isolation, database
outage, bounded batches, rollback and sanitized child errors. PostgreSQL tests
skip explicitly without a supplied private fixture; a skipped suite is not proof.
Local tests cover portions of AT-06/07 and E2E-04, not full task/timer/outbox,
real-worker, notice-delivery, restore or external-effect qualification.

Independent read-only subagent review found orphan-child containment, raw child
exception output and unsynchronized timeout assertions. All were corrected and
re-reviewed with no remaining component-blocking finding. The suggested bounded
stop-on-test-entry-failure fix is included. This review does not substitute for
Claude Code's final integrated E2E.
