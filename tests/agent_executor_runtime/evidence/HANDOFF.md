# Enrolled runtime source freeze

Exact 19-file candidate and snapshots: `MANIFEST.json`, `frozen/*.txt`.
Source files are listed individually with SHA256. Existing runner/CLI snapshots
include previously integrated lanes; runtime's assigned delta is the
container_authority constructor/runtime_for plumbing, concrete authority guard
on the container branch and permit delegation. Historical legacy publishing or
token changes in those files are not claimed as this slice's work.

Validation: 130 broad tests passed in67.93s, including runtime configuration,
retained source closure, watchdog composition, container runtime/backend and
existing HostRuntime. Eleven actual disposable PostgreSQL/Journal admission
tests passed in3.23s. Zero skips. PG teardown verified before fixture deletion.
Evidence: pure.xml/pure.log, postgres.xml/postgres.log.

Initial broad sandbox run had36 legacy child_identity_unavailable failures due
to denied ps inspection; exact same130 tests passed after running the local
fake-process suite outside sandbox. Original sandbox XML retained. No production
check was bypassed. The first70 focused iteration exposed two outdated synthetic
fixture assumptions, corrected by rejecting expired synthetic permits and testing
missing concrete authority instead of the obsolete global invocation gate.

Root review identified ancestor rename/replacement risk before later path opens.
Correction checks every ancestor, including root, for trusted ownership and no
group/world write. It applies to config/Journal, stream state/socket parents,
host workspace/artifact/bundle/mirrors and descriptor/credential parents.
Regressions reject0777,0770 and01777 ancestors even with private final files.
Root reviewed this correction; all relevant tests are included in130.

Previously frozen Linux gate/registry/adapter files remain byte-for-byte unchanged
against tests/agent_executor_linux/gate_evidence/MANIFEST.json.

No installation, qualification issuance, Docker/provider call, worker sign-in,
AWS command, configuration activation or service enablement occurred. Physical
seams in tests are explicitly synthetic; actual PG authority is real disposable
PG. A real staging launch is not claimed.

Runtime installation prerequisites and limits: services/agent_executor_runtime/
RUNTIME_CONTRACT.md. Pending owner-question integration has only a proposal;
concrete bridge receipt/observation/Continuation signatures must arrive first.

Requested full-build execution next-slice plan is separate, not executable code:
_working/runtime-build-execution/NEXT_SLICE_PLAN.md. Current fixed research profile
cannot complete INIT0024 or full build/test/publication end-to-end.
