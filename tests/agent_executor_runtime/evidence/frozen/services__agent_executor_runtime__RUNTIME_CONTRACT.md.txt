# Enrolled Linux executor runtime

This package supplies the trusted root controller and a separate containment
watchdog. It does not install, enroll, qualify, deploy, or enable itself. The
legacy subscription path remains closed. The controller is a control-plane
process with a dedicated database credential; worker containers receive neither
that credential nor the Docker socket.

## Authority and physical execution

The fixed research profile resolves `task / delegate.start_research` through the
current enrolled directory card. The per-task target operation ID remains a
separate effect identity. Admission checks the current parent session, task
credential, binding, policy, observed qualification and canonical Journal task.
The dispatcher checks the actual owner/generation, grant, card step, reservation,
controls and deadline. Direct research grants or the exact compiled research
step of a `delegate.card` grant are accepted; a capability prefix is insufficient.

LaunchAuthority returns a permit only after transaction completion. It uses the
current database lease, never the original claim timestamp; its effective expiry
is clipped to every checked expiry, deadline, measured round-trip bound and
configured clock-error bound. Failed/slow reads, clock disagreement, revocation,
wrong profile/host/card/step/brief, or uncertain prior usage refuse execution.
No independently cached authorization or replacement task authority is introduced.

The same physical Store, registered artifact resolver, original cgroup evidence,
stream supervisor client and Linux engine are composed in both processes. The
watchdog has no ability to qualify new execution. Its process survives controller
failure; its live heartbeat remains required by the existing Operator. The
controller checks live authority again while running; its loss stops the exact
retained allocation. This is bounded revocation propagation, not an assertion
that PostgreSQL revocation is atomic with an already dispatched outside action.

## Installation inputs, not defaults

`/etc/minimoi/executor-runtime.json` is a private root-owned bounded file with
schema `enrolled-executor-runtime/1`. Its exact keys are validated by
configuration.load. It pins SHA256 references to host, authority, profile,
executor mappings, host inventory, qualification requirements, policy and policy
authority, canonical task bindings, and stream-supervisor configuration. It pins
the existing canonical Journal root device/inode. A missing ownership database
or missing canonical Journal is refused; runtime never creates a replacement to
forget pending work. Configuration files must be regular single-link private
files, with no symlink traversal. Every ancestor is owned by root or the trusted
service user and denies group/world writes; even sticky shared temporary roots
are refused. The same restriction covers physical state, host workspace/artifact
roots, mirrors, socket parents and credential/descriptor parents. Secrets are excluded from repr and errors.

The controller host is dedicated to the research worker role, with clock checking
on and no effect sink. Its DSN authority paths must exactly match the pinned
configuration. Explicit installation must supply the checked directory card,
parent session, scoped credential, binding, observed qualification and unified
cutover marker; constructing AgentDirectory inserts none of them.

The retained config-source closure must include `runtime-qualification.json`
(schema `executor-qualification-configuration/1`). It binds both image digests,
profile fields except its own config digest, host/operator identity, fixed
transport/operation, readonly checkout projection digest, relay source manifest,
qualified network ID, persistent cgroup parents and exact image environments.
This avoids a self-referential digest and keeps the established Requirement
image/adapter/config digest meanings. The build receipt and retained source bytes
are independently verified. A registration manifest alone never establishes
observed Linux/runtime qualification.

## Commands and supervision

Run the fixed module as Linux root with exactly one of `validate`, `controller`,
`watchdog`. `validate` is read-only and reports `qualified:false`: installed state
validation is not a live test. The supplied units are inert templates using the
retained interpreter path. Installing or enabling them requires the deployment
review and real qualification. The stream supervisor remains its own existing
service. Do not change profile/configuration or prune physical records while
any allocation remains unresolved.

## Boundaries still requiring integration or staging proof

- Actual Linux image creation/import, readonly checkout mount, cgroup parents,
  startup gate and stream-supervisor performance must be qualified together.
- Dedicated worker subscription sign-in and exact egress are installation work;
  this package never reads/copies the owner's provider credentials.
- Observed qualifications expire. A separately approved qualification lifecycle
  must keep the installed identity current; expiry correctly blocks this runtime.
- Source-only and synthetic physical tests do not claim a live provider run,
  a successful container stop, staging availability, or paid fallback execution.
- Owner-question parking/resume is a dependent integration. Its separate proposal
  explicitly requires committed park receipts and canonical qualified continuation
  bytes before it can open that path. Ordinary waiting tasks remain denied here.
