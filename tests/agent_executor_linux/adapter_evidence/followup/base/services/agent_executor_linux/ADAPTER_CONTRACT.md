# Linux engine candidate — concrete adapter, not live qualification

This package now implements Docker create/find/inspect/start/kill using the existing one-shot root-peer Unix API; fixed configuration construction and comparison against actual inspect; durable original cgroup evidence; and required supervised stream-custody calls. It does not install a daemon, create a systemd slice, discover credentials, pull an image, call a provider or enable a profile. Operator.Store remains the sole allocation/start ledger. This physical store contains only original container/cgroup evidence and has no task/result/lease/grant authority.

## Required composition

`LinuxEngine(api=DockerAPI(...qualified version...), ownership=Store(...), registry=..., custodian=..., evidence=PhysicalEvidence(private_existing_root), kernel=LinuxCgroups())`.

The registry has **no default**. `resolve(plan, deadline=absolute_monotonic)` returns an exact `ResolvedLaunch` only after verifying retained registration, real no-symlink path identities, immutable checkout/commit, image import closure/code/config digest binding, isolated worker-auth reference and qualified network/egress binding. These are trusted installer/controller inputs, never task JSON or worker assertions. Resolving retained physical identity must remain possible after execution qualification expires or is revoked, so Stop can still act; current execution authority remains the operator's separate live qualification check. Returning a matching dataclass alone is not such qualification. Concrete registry installation and retained attestations remain root integration work.

`ResolvedLaunch` binds a canonical exact Plan, dedicated persistent role systemd slice, and either retained readonly checkout (tools) or fresh isolated worker home, per-launch relay directory, fixed brief spool and exact network ID (CLI). Private paths may not come from the model. Registry must verify real filesystem paths and artifact qualification on each resolution within the deadline. CLI auth home is intentionally writable only by the fresh worker identity for its own session state; it must not be the owner's home or an inherited sign-in.

Source-reviewed image environment allowlist: fixed PATH, LANG=C.UTF-8, role HOME, PYTHONSAFEPATH=1, PYTHONDONTWRITEBYTECODE=1, tools PYTHONPATH=/app, retained Python3.12/13/14 patch-version and SHA256 metadata. Entries are exact, no duplicates, no arbitrary variable map. The actual image Config.Env must equal the registry's approved entries. Image volumes, OnBuild, exposed ports and active healthchecks refuse. Create specifies full entrypoint/arguments/environment, two nonroot IDs, bounded tmpfs/resource limits, no privileges/caps/restart/auto-remove, explicit masked/readonly proc/sys paths, private namespaces, no extra devices/groups/binds/ports/annotations and no Docker logging driver. Actual daemon inspect must match; an unrecognized normalization is a qualification failure, not an opportunity to drop checks.

CLI entrypoint is `/opt/executor-tools/brief-entrypoint` with the immutable hardened CLI_ARGV passed as its arguments, reading only `/run/executor/brief`. Tools entrypoint is the fixed Python3 module under `/app`, readonly `/checkout`, no network/auth/relay socket. Host relay owns tools attach streams; the CLI sees only its per-launch `/run/research/bridge.sock`. These new task images are distinct from the earlier controller Dockerfile.

## Stream custodian v1

All methods receive an absolute monotonic deadline and must return/raise within it. A timed-out method is not permission to retry or create another stream. Custodian must be independently supervised and implement bounded buffers, output caps, capture from before start, exact original IDs and per-launch peer/cgroup authentication. No engine fake is supplied.

- `prepare(resolved, container_id, deadline=...)`: attach original streams before start. No Docker start, reconnect-triggered replacement or replay. Capture must already be active before this returns.
- `submit_brief(resolved, container_id, brief, deadline=...)`: once-only bounded private spool; no text in shell, environment, args or error messages. Spool must be immutable to the task and retained at the exact registered source inode/path before start.
- `status(container_id, deadline=...) -> StreamStatus`: binds container ID and canonical plan digest; `prepared/from_start/healthy/complete/truncated` are actual supervision evidence. For tools, health covers bounded protocol stdout plus stderr independently of CLI logs.
- `close_input(container_id, deadline=...)`: half-close only original tools stdin; preserve output drain; no signal, reattach, replay, start or ID change.
- `snapshot(container_id, limit, deadline=...) -> Capture`: bounded full CLI stdout/stderr and bound StreamStatus. Tail, rotation, dropped capture or lost original stream cannot count as complete.

CLI capture may be complete while the healthy tools process is still running, allowing the operator's bounded EOF grace. Once tools exits, its final drain must also be complete. Tool protocol bytes never become the published CLI answer. Bad/overflowed tools transport makes CLI logs incomplete/truncated. Real stream custodian and host relay are required dependencies; this candidate does not simulate them in production.

## Physical evidence and containment

Systemd/cgroupv2 host only. Each role needs a pre-existing root-owned persistent slice such as `minimoi-exec-cli.slice`, with no reuse while its original allocation is unresolved. The slice must outlive Docker's per-container scope. The engine captures boot UUID, exact cgroup2 mount identity, persistent parent device/inode, original PID/start ticks and exact `/docker-<container_id>.scope` membership after acknowledged start. It fsyncs immutable witnesses into a private operator-owned evidence directory; shared/exclusive bounded locks prevent readers seeing the temporary two-link publication window. A changed witness cannot overwrite the original.

A known Docker exit is separate from descendant-empty proof. Created never started, missing witness, fast exit before capture, changed boot/mount/inode, wrong original membership, removed parent, or populated parent yields no empty proof. `cgroup.events populated=0` on the same captured parent supplies recursive descendant emptiness; Running=false/Pid=0 alone never does. Capture brackets PID membership with start ticks to reject PID recycling. Actual Linux filesystem/mount/namespace checks still require host qualification. Persistent parent exclusivity and inability of the task to migrate host cgroups are qualification requirements.

Fast exits before capture remain unknown. A qualified startup gate may be needed to make successful original-process capture reliable before releasing real task work. This candidate does not invent capture for an already-exited PID. Unknown start acknowledgment remains the operator's existing irreversible ambiguity; the adapter never retries it. Stop uses exact inspected IDs and SIGKILL only, and its return is not proof. It does not remove containers, slices, logs or witnesses.

## Validation and remaining qualification

47 local tests pass (no skips): synthetic Docker inspect/state and explicit fake registry/custody, real private evidence files, synthetic kernel read cases. They cover configuration substitution, credentials/socket-related mount substitution, private namespaces, image environment/import defaults, original-ID lifecycle/no retry, missing capture, PID/cgroup/boot/parent binding, immutable durable witnesses and reader/writer publication race. They do not establish actual Docker field normalization, Linux cgroup/namespace isolation, stream/relay supervision, provider authentication, egress denial, image closure, watchdog timing or staging readiness.

Actual qualified Docker API version is an installer input. Historical staging Docker25 usually supports API1.44; fixture1.45 is only a synthetic transport value. Re-inventory rather than assuming version compatibility. Local filesystem fsync and required registry/custodian calls are not an OS-enforced Python sandbox; all timing bounds must be measured under the real supervised runtime.

Source references: [Docker Engine API](https://docs.docker.com/reference/api/engine/), [Linux cgroupv2 populated semantics](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#un-populated-notification). No live Docker/AWS/model calls were made for this implementation.
