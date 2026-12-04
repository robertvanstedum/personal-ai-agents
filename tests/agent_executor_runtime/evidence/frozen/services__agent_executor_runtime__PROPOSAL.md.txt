# Enrolled executor runtime composition — implementation proposal

2026-12-04. **Proposal only.** No runtime, runner, dispatcher, enrollment,
configuration or service changes are made by this document. The Linux registry
and gate candidates remain frozen. Root approval and assignment of the named
existing-file seams are required before implementation.

## Outcome and boundary

Provide one concrete installed path from the existing enrolled dispatcher to the
container operator, with an independently supervised watchdog. Preserve the
existing canonical task Journal, PostgreSQL task/binding/directory/qualification
authorities, local operator ownership Store and original container identities.
No additional task registry, credential issuer, qualification callback supplied
by configuration, arbitrary Python factory, environment activation flag, provider
fallback, image build or automatic qualification record is introduced.

The first topology is a trusted root controller co-located with access to the
**actual canonical task Journal** and enrolled dispatcher database. A journal
copy on a worker is insufficient. If staging cannot supply that topology, remote
authenticated permit transport is a separate required slice, not a timestamp-only
Permit over HTTP. This proposal does not claim topology has been installed.

## Source findings that determine the seams

- `DispatcherStore.enrolled`, `_txn`, `_execution` and
  `JournalDispatcherScope.guard/check_item/transaction_checks` already establish
  Journal -> cutover -> installation -> current item/scoped authority ordering.
  `check_item` resolves the unique applied `mc_task_operations` task/card mapping,
  current fence, exact worker and task/holder/lead/ancestor controls.
- `ExecutorAdmissions.resolve` authenticates the private exact task credential;
  `_identity` binds host, assignment, descriptor and Subject;
  `_authorities` checks binding, current policy and StoredQualifications. Shared
  directory/parent-session hooks are being changed by their assigned owner.
- `_renew_v2` already obtains the new lease using `UPDATE ... RETURNING
  lease_until`, but returns bool. Runner `_container_permit` consequently uses the
  original claim timestamp. A fresh enrolled authority transaction can read the
  actual current lease after existing renewal without editing dispatcher Store.
- `HostRuntime._launch` calls constant-false `invocation_qualified()` before its
  container branch. Keep denial for the legacy subprocess branch; qualify only
  the exact installed container route through the concrete new authority.
- Existing `_run_v2 --subscription-research` requires an executor token and an
  HTTP-only worker path; `_dispatcher` explicitly rejects a token with DSN. Do
  not silently turn this unprivileged worker mode into a root DB controller.
- Operator `qualification(profile,intent)` is called before allocation/starts
  and permit-bearing reconciliation. Its implementation must be the concrete
  authority method below. Registry presence or Profile.matches is insufficient.
- Operator watchdog checks another live PID's recent same-boot heartbeat. The
  watchdog loop is real but currently lacks installed executable composition.

## Proposed new package and exact private interfaces

`services/agent_executor_runtime/`:

1. `authority.py`: concrete `LaunchAuthority`, exact frozen `LaunchCheck` result.
2. `configuration.py`: bounded, duplicate-key-refusing private fixed-schema
   configuration loader; immutable identity/path/configuration pins.
3. `factory.py`: `compose_controller(config)` and
   `compose_watchdog(config)` using concrete imported implementations only.
4. `__main__.py`: fixed `controller`, `watchdog` and read-only `validate`
   subcommands; configuration at a fixed root-owned installation path.
5. `units/`: inert systemd examples and an installation checklist. Never enable
   or restart services from import or validation.
6. Focused tests and a retained evidence/closure manifest.

`LaunchAuthority` requires exact `DispatcherStore.enrolled(...)`, the SAME
`ExecutorAdmissions` object/scope, actual TaskService/Journal, retained Profile,
exact host/runner identity, installed directory route/card references and
StoredQualifications. Construction rejects mismatched object scopes, unscoped
stores, missing unified-enrollment linkage and ambiguous profiles. No injected
predicate or general resolver substitutes for these types.

Proposed methods:

- `check(intent, *, renew: bool) -> LaunchCheck`: fresh authority transaction,
  returns only after successful transaction completion. No raw token or runtime
  session secret appears in the result or its repr/logs.
- `permit(intent) -> container_backend.Permit`: calls `check(..., renew=True)`,
  preserves the actual database lease in its internal result, and emits only the
  narrower effective validity bound required by the existing Permit contract.
- `qualified(profile, intent) -> bool`: verifies the exact configured Profile
  and performs `check(..., renew=False)`. True is returned only after all real
  authorities succeed; denial/DB uncertainty cannot become True. This concrete
  bound method fills Operator's existing qualification callback slot.

`LaunchCheck` includes request/generation, exact task/card/fence, host/runner,
installation/epoch, selected seat/card/parent-session identity references,
profile digest, raw DB `lease_until`, DB checked-at time and effective validity
end. It is private trusted process data, not a deserializable external grant.
Keep Subject, qualification and historical evidence JSON unchanged.

## Authority transaction and exact comparisons

1. For renewal, call existing enrolled `store.renew(... protocol=2,
   runner_id=exact_runner)` and require True. Then perform a NEW full enrolled
   transaction. A Stop/revoke between those transactions causes refusal. No
   locally calculated `now + lease_s` or original-claim timestamp is used.
2. Enter the existing `_tx` machinery, lock the exact request via `_item`, and
   call `_execution` before grant/route/receipt suffix locks. Reuse the existing
   scope final transaction checks after waits. Do not acquire a new directory
   parent prefix after downstream locks; consume the directory owner's settled
   pinned BindingStore/EnrollmentStore composition.
3. Require current request/generation/runner, live state and DB lease using
   `_owner_refusal` with a newly sampled DB clock after waits. Require no cancel,
   ending/held reservation, unknown usage or unresolved prior generation. Check
   current item grant with `_grant_refusal`, route availability/authority liveness
   and exact minute reservation. Do not reuse USD-budget logic as minute proof.
4. Require `claude-code.subscription`, `minutes`, actor `claude-code`, scope
   `research`, configured principal/environment, exact enrolled host and runner,
   and the configured managed seat/card/runtime. A desktop or same-vendor seat
   cannot qualify merely because the actor string matches.
5. Reuse the unique applied task/card mapping and ExecutorAdmissions resolution;
   authenticate the actual issued executor credential and full Subject. Bind
   current directory parent session, assignment reference, policy, binding,
   observed qualification and their expiration through the owner-provided hooks.
   No task identity is parsed out of job_id; no bearer token is exported.
6. Compare intent repository and immutable commit against authoritative item
   columns and retained Profile. Require byte-exact
   `commands.PREAMBLE + item.brief`, exact authoritative deadline, expected
   profile ID/digest, and installed output bound. Reject NUL/oversize brief.
   The launch UUID is a new local ownership identity, never task authority.
7. Initial cap must be no greater than current remaining reserved minutes and
   the existing 30-minute bound. Reconcile prior usage using canonical recorded
   generation/attempt evidence plus the actual existing runner journal; unknown
   or unaccounted generations refuse. Do not count the same settled attempt
   twice. Do not silently replace the existing `_unsettled` accounting with a
   larger DB-only cap. The retained launch cap is never recomputed upward on
   renewal; Operator's first-start monotonic cap remains authoritative.
8. Qualification must bind the exact physical profile closure. Existing
   Requirement has one image digest plus adapter/config digests; the retained
   configuration source manifest must explicitly cover BOTH image IDs, helper/
   gate/relay sources, checkout projection/commit, auth identity provenance,
   host/egress/cgroup/mount requirements and effective runtime settings. No hash
   cycle: the manifest does not contain its own hash or the derived Profile
   digest. The actual trusted build/qualification producer supplies these
   bytes. Check their semantic fields against the registered Profile, not only
   the manifest filename. Preserve existing QualificationStore schema/digests;
   do not reinterpret a prior single-image qualification as pair qualification.
9. Read raw current DB lease and current checked enrollment, parent session,
   binding and qualification expirations under their already-held locks.
   Effective validity is at most their minimum and the task deadline. Recheck
   all clocks after downstream waits; transaction/commit failure returns no
   successful result. A bounded configured connection/statement/lock timeout
   must fail closed rather than indefinitely blocking the controller.
10. Use the existing verified host/authority clock discipline. Preserve raw DB
    time in LaunchCheck; subtract any established clock-error allowance when
    deriving a local effective expiry. Never extend a DB lease. Permit's local
    freshness timestamp is sampled after successful checks with the same trusted
    clock used by Operator; merely relabeling stale DB evidence with a fresh
    local timestamp is prohibited. Excessive latency/skew refuses admission.

The final expiry extraction should be an owner-approved borrowed snapshot from
ExecutorAdmissions/EnrollmentStore/directory hooks, not a second authentication
implementation or a second enrollment table. Required snapshot: exact checked
Subject, immutable credential ID, checked binding/parent/directory association,
and the current already-locked expiry bounds. If the owner does not expose that
snapshot, the new adapter may read only those exact already-authenticated rows;
it must not bypass parent validation or reacquire a new lock prefix.

## Controller and watchdog composition

Controller creates the concrete canonical TaskService, ExecutorAdmissions and
`DispatcherStore.enrolled` from the same retained installation configuration and
host inventory as the dispatcher door. Pins include actual canonical Journal
root identity; creating an empty journal or selecting a clone must refuse.
The directory supplies stable seat identity; ExecutorMapping remains the narrow
existing task/assignment/host link, not a private replacement directory.

Compose one physical stack:

`Store -> LinuxCgroups + LinuxClock -> DockerAPI + PhysicalEvidence ->
FilesystemRegistry(ReadOnlyCheckoutMount) -> streams.Authority -> rpc.Client ->
LinuxEngine -> Operator(LaunchAuthority.qualified) -> Backend -> HostRuntime`.

Reuse the separately running stream supervisor's private `control.sock` and
server UID. Compare all ownership/registry/evidence/Docker path/version pins with
its installed configuration; do not create a second stream service in-process.
Require root control-plane identity on Linux; model-bearing roles remain
UID65531/65532 without Docker socket, database or controller credentials.

The watchdog is a separate systemd process with the SAME physical Store,
operator ID, profile set, clock/boot, registry, evidence, Docker endpoint and
stream supervisor. It has a distinct session/PID and calls only
`watchdog.run/operator.watchdog_once`. It never launches or renews permits.
It need not receive task credential/DB secrets simply to contain existing IDs;
its concrete watchdog composition refuses any attempted qualification/launch.
A controller restart gets a new session and retains original-ID readback/Stop,
never continuation or replacement. Services never delete ownership, registry,
stream records, journals or tombstones on restart.

Units order stream supervisor and watchdog before controller readiness.
Stopping/killing the controller leaves watchdog active. Watchdog failure is
independently supervised; stale heartbeat refuses new starts. Controller shutdown
requests Stop; a crash is covered by unchanged durable expiry and watchdog.
Configuration validation is read-only; constructors that create schema/files
are deferred until explicit execution, after installed-state validation.

## Existing-file edits requested, not made

- `cli.py::runtime_for`: add a `container_authority=None` argument and pass it to
  HostRuntime. The new installed runtime entrypoint supplies the concrete object
  and Backend. Leave `_dispatcher` and ordinary legacy `run` behavior untouched;
  optionally make the old subscription switch explicitly refuse with
  `installed_subscription_runtime_required`. Do not widen it into DSN/root mode.
- `runner.py::HostRuntime.__init__`: retain a concrete LaunchAuthority only when
  its exact Backend/operator/Profile/host bindings agree. Missing authority is
  denial, not legacy fallback. Tests must construct an explicit authority seam;
  configuration cannot provide arbitrary factories or callbacks.
- `HostRuntime._launch`: the installed exact container branch performs scoped
  admission and routes to `_run_container`; all absent/mismatched/unqualified
  branches refuse. Keep `subscription.invocation_qualified()` unchanged and the
  shared-process subscription route closed.
- `_container_permit(claim, intent)`: retain local Stop/offline/clock checks,
  then call the concrete authority with exact intent. Replace bool-renew plus
  original-claim lease use. Update its three `_run_container` call sites.
- `_run_container`: retain Session intent journaling and restart semantics.
  Compare the constructed intent through actual authority before launch; use
  only the retained intent for later permits. Do not change result/publication,
  usage settlement or generic subprocess paths.
- **No DispatcherStore, BindingStore, EnrollmentStore, directory, operator Store,
  frozen Linux gate or consumer784B edits are requested for this initial slice.**
  Any necessary public borrowed expiry snapshot is assigned to its existing owner.

## Acceptance and remaining decision points

Use actual temporary PostgreSQL directory/binding/enrollment/qualification/item
rows plus canonical temporary Journal, with explicit synthetic physical seams.
Test wrong host/request/generation/seat/card/profile/commit/brief/minutes/output,
parent/task credential revoke/expiry, policy/restore rotation, Stop and lock-wait
expiry, missing qualification and forged callback/config activation. Prove renewal
beyond the original claim returns actual current DB lease but never enlarges
cap/deadline/qualification expiry. Prove rollback/commit loss yields no Permit.

Composition tests cover watchdog-only containment, dead watchdog denial,
controller restart, supervisor restart/custody loss, original-ID ambiguity, no
replacement, full graceful EOF and credential isolation. A later real Linux
trial must cover actual images, readonly FIFO mounts, startup timing, separate
worker sign-in and successful end-to-end retained output. No synthetic record
qualifies the real subscription profile.

A DB Stop/revocation and local Store Stop are distinct serialization domains.
The gate serializes GO against local Stop; fresh DB checks plus bounded permits
and polling constrain propagation from task controls. This composition must not
claim instantaneous DB-revocation-versus-GO linearization. Root must confirm the
existing bounded Stop/authority-loss contract; if stricter ordering is required,
a reviewed cross-domain fencing bridge is additional work, not a timestamp fix.

Before implementation: root assigns the named runner/CLI seams, directory owner
settles linked-session borrowed expiry APIs, and root confirms canonical Journal
co-location/host topology. Source-only implementation may proceed with denial
until missing installed identity/qualification exists; no fake default fills it.
