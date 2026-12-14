# Native coordination oversight hardening · draft 1

## Purpose

Add an operator-run Python oversight command for the native coordination v1 lead. It observes the authorized lead inbox, detects overdue or stalled open work and route revocation, and records durable deduplicated alerts. It has no background service, external notification, network destination, model invocation, or unbounded retry.

## Inputs and bounds

The tool uses the existing authenticated `Client` under the lead's libpq service configuration. Each pass requests at most a configured number of pages, each at the database limit of 100 rows. The page count, stall threshold, per-work actions, and process wall-clock budget are bounded. The tool is a finite one-shot invocation; operators schedule it externally if desired.

The alert ledger is a private SQLite file. Alert identity is `(work_id, condition, revision)` so repeated sweeps do not create duplicate notices while a transition creates a fresh record. A sidecar lock admits one sweep process at a time. Its stable UUID pagination cursor resumes across invocations when the page cap or time budget ends a pass. A notice is written and committed before any optional hold is attempted. Output contains identifiers, condition, phase, revision, and action result, never the brief or answer.

## Detection and controls

A lead inbox item with `blocked=true` is reported as revoked/expired oversight. For unblocked items, the latest authorized history event time is compared with a configured maximum idle duration. Missing history or an unrecognized timestamp is surfaced as an inspection alert and never causes a write. Accepted and withdrawn work is absent from the inbox; held work remains visible and is not reissued.

Default mode is observe-only. Optional `--hold-stalled` allows the lead to issue the existing `stop` transition for a stalled claimed/returned/verified item, moving it to a controlled `held` state. Before that call the tool emits and durably records the alert. It never automatically offers, reassigns, retries a reviewer, accepts a result, or closes a hold. Revoked/expired items cannot be mutated by this tool; it reports them for operator action.

Each hold uses a persisted fresh command UUID and the observed revision. A retry of an uncertain response reuses that exact command packet, with a hard maximum of one replay attempt per invocation. Before a hold or retry, the tool re-reads lead-authorized state and confirms the route remains unblocked and the same revision is still in a holdable phase. An operational connection failure is treated as uncertain and may receive one exact replay; permission, stale-state, and transition errors are hard failures. A stale revision requires a new inspection; it is not automatically regenerated. There is one logical hold command per `(work_id, revision)`. Delayed queued work is checked against its due timestamp so it is not falsely reported as stalled.

## Acceptance evidence

Tests use an isolated PostgreSQL cluster and distinct lead role, exercise real inbox/read/stop calls, and verify notification-before-hold, idempotent alerting, restart recovery, attempt caps, revocation visibility, and behavior on mixed-volume pages. A bounded multi-minute soak repeatedly sweeps a synthetic open backlog and records runtime, database availability, ledger size, and duplicate suppression. All data and sockets remain under the temporary test root and are removed on exit.

## Integration amendment

An automatic hold requires an earlier alert for the exact revision and an investigation interval. Default to five minutes between first warning and eligibility for suspension. Re-read the state and refuse if it changed, rights closed or history is incomplete. A pending command has at most two sends in total. After the final uncertain send, perform readback only. A matching stop event is confirmation. Otherwise leave a visible unresolved disposition for the lead. Each pass owns a nonblocking lock and resumes from the saved item cursor. In-flight database calls retain their own timeouts.
