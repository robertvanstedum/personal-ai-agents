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

`executor_install` writes all of this from the operator's own values, for one host and
one commit; `readiness` reports what is missing without changing anything. Order,
commands and prerequisites: `EXECUTOR_SETUP.md`.

- `register` writes the live configuration without any task. `enroll` replaces it for
  one task, always starting from what was registered, so no enrollment adds to another.
- Every registration has its own copies of the pinned files, in a folder named by their
  content. A stopped or refused `register` leaves the configuration in use as it was.
- The retained sources are one file, and `register` measures a complete verification on
  the machine itself: the engine repeats it up to seven times in 250 ms. A review edition
  is not measured; it is a commit of the same repository.
- The profile's egress digest covers the proxy's image, command and host list. The
  installer refuses a network with a route out, a host address or another list, and
  `enroll` refuses when the network or proxy differs from what was registered.
- The worker's fixed environment names that proxy. Only the proxy and the CLI containers
  of both seats are on its network.
- A reboot drops the checkout's read-only mount. The controller puts it back when it
  starts; every launch still verifies it.

## Switching over, the independent check and the database role

- `switch_over` is the only command that makes the installation and the two permanent
  markers. Every check of the board runs under the locks that keep new work out, and a
  step is kept only with the code of a trial that found the same facts. It has its own
  database file: the executor's role cannot switch.
- `agent_executor_observer.check` is a separate program that nothing in the runtime calls.
  It takes the container settings from the runtime, because those are under test, and
  judges the running container by its own list. A point that could not be tried counts as
  failed. It removes the earlier evidence first, so a pass never outlives a later failure.
  It runs as root on the same host: it is a second look, not a second party.
- `database_role` lists what the one role of controller, admissions and `enroll` may do.
  The Postgres tests run through that role with exactly those rights.

## Commands and supervision

Run the fixed module as Linux root with exactly one of `validate`, `controller`,
`watchdog`, optionally followed by `reviewer` (see below), or `admissions` alone. `validate` is read-only and reports `qualified:false`: installed state
validation is not a live test. The supplied units are inert templates using the
retained interpreter path. Installing or enabling them requires the deployment
review and real qualification. The stream supervisor remains its own existing
service. Do not change profile/configuration or prune physical records while
any allocation remains unresolved.

## Admitting approved cards

After the dispatcher cutover, admitting a card checks the live credential of the
executor that will run it. Those files stay with root on this host, so `admissions`
does that half of the partnership worker's work here, for both installations:

- It sends only admissions, looks up their lost answers, and stops cards whose task
  has moved on. Fences, notices and the runner door stay in the container.
- The permanent cutover marker decides which of the two admits. There is no setting.
- Before the approval is spent it checks the executor's authority and its time left,
  the card's class and the task's lineage. If this host or the executor is not ready,
  or no installation (or more than one) has the task, the card stays pending. A fault
  of the card itself is refused, where the board shows it. The same checks run again
  inside the admission, and those are what count.
- It reads each installation's own files, again when the configuration or a credential
  changes or a pass fails. An installation whose files cannot be read holds up only its
  own tasks. Both must use one database file; if that fails, everything waits.
- Only root tasks: a child task's card is refused (`paid_child_task_refused`).

## The reviewer seat

Independent review of a publication runs as a second installation of this same
runtime on the same machine, with its own host identity, worker sign-in, ownership
store, evidence and stream state. `reviewer` selects its fixed configuration files
(`/etc/minimoi/executor-runtime-reviewer.json`, `/etc/minimoi/streams-reviewer.json`).

- Its profile is `claude-subscription-review-v1`, qualified once. The profile and
  its closure carry no commit and no checkout: each launch names the result commit,
  and the registry resolves only the checkout registered for that repository and
  commit (`install_review_edition`), verified against the launch.
- LaunchAuthority requires that checkout to be installed and behind its read-only
  mount before anything is allocated. A create that fails later stays an unresolved
  allocation and holds the seat. A reboot drops the mounts; the reviewer controller
  puts them back when it starts.
- Its host must offer the capability `seat:independent-review`; a host with any
  other profile must not. The dispatcher gives a host with a `seat:` capability only
  items that require it. LaunchAuthority requires that capability on the card for
  this profile and refuses it for every other one, and accepts only the `review`
  step of an owner-approved card. A direct research grant never reaches this seat.
- The publisher asks for the card (`services/agent_publisher_runtime/review_launch.py`)
  and later records the verdict from the dispatcher's completed item and the
  operator's retained launch, which must agree. It never approves or starts a card.
- Review cards use their own root task, held by the published task's verifier seat.
  That task needs an executor mapping and credential like any other enrolled task.
- `validate` and `controller` for the reviewer refuse two installations that share a
  host or operator identity, worker sign-in, ownership, evidence, stream, artifact or
  workspace directory. The watchdog makes no such check, and every file pinned by the
  reviewer's configuration is its own copy: a change to the first installation
  cannot keep it from starting. They share the journal and the registry.
- `reviewer_install` derives the seat from the first installation and enrolls one
  review task at a time. Order, commands and prerequisites: `REVIEWER_SETUP.md`.

## Boundaries still requiring integration or staging proof

- Actual Linux image creation/import, readonly checkout mount, cgroup parents,
  startup gate and stream-supervisor performance must be qualified together.
- Dedicated worker subscription sign-in and the egress proxy have not been tried live;
  this package never reads/copies the owner's provider credentials.
- Observed qualifications expire within the hour; expiry correctly blocks this runtime.
  The independent check has run only against a synthetic engine, never on Linux.
- Source-only and synthetic physical tests do not claim a live provider run,
  a successful container stop, staging availability, or paid fallback execution.
- Owner-question parking/resume is a dependent integration. Its separate proposal
  explicitly requires committed park receipts and canonical qualified continuation
  bytes before it can open that path. Ordinary waiting tasks remain denied here.
