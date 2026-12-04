# Build phase successor contract — tools-contained preparation

Approved direction: use the existing tracked tools container/cgroup, not a new
host copier or preparation process. Shared source changes remain a separate
successor delta from the frozen research runtime.

1. Profile is exactly `claude-subscription-build-v1`, operation exactly
   `task/delegate.start_build`. Registry prepares empty launch-specific workspace
   and a separate control directory/spool using bounded metadata operations.
   Readonly retained base and fixed readonly build manifest bind the exact Git
   commit/tree, full file modes/blob hashes and declared Git symlink data.
2. Canonical Operator Store records physical preparation intent before starting
   tools. Existing Docker creation, startup barrier, original PID/cgroup capture,
   GO and ACK semantics remain unchanged. Docker requests retain their2s bounds.
3. Fixed tools entrypoint copies verified base bytes into the empty workspace
   after GO. It accepts no MCP input and executes/imports no repository code until
   copy/verification and readiness write complete. Python import roots are the
   retained image, never the writable workspace. Symlinks are preserved as Git
   data with internal relative targets; traversal/copy/edit never follows them.
   Source/tree byte/file/depth/time bounds are explicit. Partial copy is retained,
   never repaired or retried under the same launch after failure/restart.
4. A pre-created readiness spool is a separate fixed mount outside workspace;
   the model's tree tools cannot name it. Its original dev/inode/uid/gid/mode/nlink
   are retained. Fixed copier writes bounded canonical bytes binding original
   launch/intent, profile, base commit/manifest/tree digest and workspace identity.
   Host independently checks original spool identity, exact values and tools
   original running/cgroup/stream custody. Partial/missing bytes are not ready.
5. Test code has the tools UID and could write that spool later. Therefore first
   readiness verification MUST precede CLI start and any untrusted MCP input or
   repository execution. Store commits irreversible preparation-complete evidence
   and receipt digest once. The spool is never re-read to authorize restart or
   substitute another phase. Controller restart contains originals; it cannot
   reuse a ready receipt to launch CLI. A later forged receipt grants nothing.
6. Operator waits after both container starts and before Claude invocation release, with explicit phase bound
   clipped to the already retained original lease/deadline/cap. Ordinary fresh checked lease renewals may continue, but the fixed preparation
   maximum, original task deadline/lifetime and time budget never move; an expired
   lease is irreversible. No cached-permit extension or replacement allocation. Recheck qualification,
   Stop, boot, lease, phase/receipt and exact role IDs immediately before CLI
   start. A failure, timeout or ambiguous completion stops the original pair.
7. Independent watchdog uses current original-ID containment. It cannot close or
   free ownership while tools/copier may still write; existing actual cgroup
   emptiness/start-settled proof applies. Partial tree and control records survive
   failures/restarts and remain associated with their original allocation.

## Exact expected shared edits, pending final assignment/implementation

- operator profile: additive exact build profile spec; core: physical preparation
  phase gate between existing tools-start and CLI-start; Store: no new task table,
  only existing allocation body's preparation intent/evidence fields if needed.
- Linux registry/config/adapter: build-specific empty workspace/control paths,
  readonly full base and config mount, exact effective inspect, readiness readback.
- Runtime authority/config/factory/closure and container_backend LaunchIntent:
  explicit build ID/operation selection, exact grant/card/brief binding and output
  collector. Coordinator ExecutorAdmissions mapping changes belong to its owner.
- New build tools/CLI/gated entrypoints and image templates; existing research
  helpers and their image semantics remain unchanged.
- Stream supervisor: only if required for explicit readiness/no-pre-CLI-input
  enforcement. No readiness messages on MCP stdout. Existing IDs/stream custody
  remain authoritative; coordinate any source delta with its owner.

## Required tests

Successful copy of real-size registered base; executable modes and legitimate
Git symlinks preserved without traversal; no extra/missing/modified base entry;
new link/hardlink/device/FIFO/path escape refused; timeout/Stop at each copy stage;
controller death before/after tools GO, readiness write and ready commit; partial
spool, replaced spool/root inode, wrong launch/container/base/profile; original
lease expires while ready arrives; no MCP input before readiness verification;
late/forged/replayed readiness cannot authorize; original descendants prevent
terminal/free; no repair/re-copy of a partial workspace; no research regression.

Full build quality/publication still requires separately isolated independent
checks and review of exact retained bytes. Build test output is provisional.

## Approved second preparation gate

Existing Permit.validate requires checked_at freshness <=5s. Therefore both
original containers start normally and their cgroups are captured; the Claude
invocation (not its container) remains blocked on a second root-controlled gate.
The host anchors its original FIFOs before CLI container start. Fixed CLI helper
reports READY and waits up to the fixed60s preparation maximum without importing
repo code or starting Claude/MCP. Readiness from the tools copier is separate.

Controller reconciliation supplies fresh checked permits as usual. Operator
checks actual current authority, never revives expired lease, and clips the fixed
preparation maximum to original task deadline/cap. After exact copy readiness,
host retains release intent, performs one bounded nonblocking GO under existing
Store Stop lock, waits for ACK outside that lock, then marks preparation complete.
Unknown GO/ACK remains irreversible and stops the original pair. Controller
restart never reopens or re-releases the second gate. Research gate stays2s.

Store phase and runtime progress must distinguish container preparing from
Claude invocation released; original container Running alone is not model-started.
