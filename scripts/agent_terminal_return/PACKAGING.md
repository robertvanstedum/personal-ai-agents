# Terminal companion packaging contract

Source-only tooling; no image build, download, provider call, deployment, or host qualification is performed here. Leave TERMINAL_RETURN_ENABLED=0. Root coordinates the active Grok changes and chooses an approved base afterward. Never replace or recreate the protected portal or scheduler to install this companion.

## Exact image inputs

Operator exports `{ "image": "registry/image@sha256:<64 lowercase hex>", "files": { "relative/source/path.py": "<sha256>", ... } }` from the exact approved base image's `/app` source. Include every existing source/schema file (not secret/config/runtime file contents). Inventory completeness and provenance must be verified by the operator against that digest; the packager cannot authenticate a supplied inventory. It never reads Docker, a registry, AWS, or live configuration.

Run `python -m scripts.agent_terminal_return.package --base-inventory /approved/source-inventory.json --output /fresh/build-context` from the reviewed repository. Output is a Dockerfile, exact source-manifest.json and file-specific overlay. Expected dependency hashes come from the reviewed source. Existing differing dependencies refuse packaging, except the explicitly reviewed core/lead_wake/publication.py, services/partnership_tasks/terminal_return.py, and new companion/scripts files. Absent dependencies are copied individually; no whole-core or whole-portal overlay exists. A Grok-modified dependency requires owner reconciliation and reviewed source alignment, never an automatic overwrite.

Closure covers top-level imports, explicitly enumerated deferred receiver-path imports, parent packages and CoS/partnership schema resources. Unrelated lazy portal factory/producer/model routes are excluded. Base may retain unrelated source but companion never boots those services. The manifest also records the inventory digest and chosen base. Do not claim AST analysis proves every possible dynamic path. MC/CoS regression and image import/smoke qualification are complementary gates.

## Required candidate checks (operator only)

Build only from the approved immutable image, without installing packages. Candidate must already contain compatible Python, Flask, requests, jsonschema, referencing, psycopg2, and Gunicorn. Preflight checks hashes, imports installed packages and receiver modules, and refuses any loaded local runtime module omitted from the manifest. No development server is used by the generated image. Production entrypoint runs one Gunicorn worker/four threads after preflight and explicit enabled=1; startup refuses incomplete config. Unix file locking and canonical store dependencies remain the isolation boundary, not worker count.

Run image checks with no production mounts, credentials or network, writable disposable `/tmp`, workdir `/app`, overridden entrypoint `python`:

- `-m scripts.agent_terminal_return.preflight` (hash/import/Gunicorn qualification only; no activation)
- `-m scripts.agent_terminal_return.smoke` (stdlib unittest; no pytest needed). Use module form so repository imports resolve. The fixture creates synthetic History before startup, then prohibits recovery/BindingStore construction. It proves factory default refusal, complete CoS startup, canonical note bytes, persistent absent-attempt fences, next-attempt delivery and pending-turn preservation. Network is blocked in Python and must also be disabled at container level.

The local smoke does not qualify MC database access inside the candidate image. Full MC startup has separate disposable PostgreSQL regression evidence. Root still needs actual candidate-image MC qualification against disposable infrastructure if activating MC. No passing local test is represented as image or live E2E evidence.

## Configuration and mounts

`runtime.example.json` is an inert environment mapping, with placeholder URLs/identity and no credential values. Owner access URL must be the configured base service URL: AccessClient appends `/internal/lead-return/v1/access/check`; do not supply that suffix twice. For MC replace CoS-specific keys with TERMINAL_RETURN_MC_GUILD_DIR=/canonical/mc-guild, TERMINAL_RETURN_MC_BASE_FLOOR=<exact current floor>, TERMINAL_RETURN_MC_DSN_FILE=/run/secrets/canonical-mc-dsn. Set LEAD=mc. Environment/principal/owner aliases must match authoritative source bindings.

| Input | Access | Required scope |
|---|---|---|
| Reviewed image source and schema resources | RO | Exact manifest |
| Three distinct private token files | RO | Terminal-only ingress; scoped task outbox/source read; current owner access lookup |
| Dedicated /state/terminal-return directory | RW, persistent | Same receiver principal/environment across restarts; never shared with unrelated receivers |
| CoS canonical conversation root | RW | Same physical history and flock as live scheduler; no alternate/copied tree |
| CoS shared lane root | RW | Exact live enabled scheduler lane inode |
| CoS binding database directory incl WAL/SHM | RO | Exact live authoritative database, no copied snapshot; read-only WAL support qualified on target filesystem |
| MC guild conversation directory | RW | Same physical canonical conversation lock/files |
| MC DSN private file | RO | Only approved canonical floor/turn ledger access; no model/service-admin credentials |
| /tmp | RW, ephemeral | Synthetic smoke or bounded runtime temp use |

Mount only inputs for the selected lead. Use approved non-root UID/GID with existing file permissions (no chmod/chown of live roots), read-only root filesystem, dropped capabilities/no-new-privileges, bounded CPU/memory/PIDs and approved private service network. No provider credentials, Docker socket, broad host mounts, or portal/scheduler startup. Inherited image environment must be audited by root; this source tooling makes no claim that environment filtering provides OS isolation. Candidate mounts must preserve advisory lock semantics and exact canonical identity.

Health is static process liveness only. Keep separate kind-aware terminal endpoints and root's pre-attempt pending gate; never redirect the generic helper/wake URL here. Before activation root must verify actual current access, scope, same-lane exclusion, canonical UI visibility, restart/persistent fences, RO WAL and no pending-turn mutation. The passive scan is limited by 4096 files, 16MiB/file, 64MiB aggregate and a cooperative three-second validation budget; blocking filesystem calls cannot be interrupted by that Python budget. Large live histories can legitimately hold publication retryably and require capacity/latency qualification, not automatic recovery or deletion.

The task service queues an end-of-task message only for a lead named in its `PARTNERSHIP_TERMINAL_RETURNS` (for example `mc,cos`; unset means none). Set it only once that lead's receiver runs and the worker has the matching `PARTNERSHIP_{MC,COS}_TERMINAL_RETURN_URL` and `_TOKEN_FILE`. Tasks that ended before then get no message. An enrolled executor builds its own task service and queues none.
