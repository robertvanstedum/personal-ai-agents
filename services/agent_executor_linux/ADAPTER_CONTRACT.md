# Linux engine candidate — concrete adapter, not live qualification

This package now implements Docker create/find/inspect/start/kill using the existing one-shot root-peer Unix API; fixed configuration construction and comparison against actual inspect; durable original cgroup evidence; and required supervised stream-custody calls. It does not install a daemon, create a systemd slice, discover credentials, pull an image, call a provider or enable a profile. Operator.Store remains the sole allocation/start ledger. This physical store contains only original container/cgroup evidence and has no task/result/lease/grant authority.

## Required composition

`LinuxEngine(api=DockerAPI(...qualified version...), ownership=Store(...), registry=..., custodian=..., evidence=PhysicalEvidence(private_existing_root), kernel=LinuxCgroups(), clock=the_same_trusted_operator_clock)`.

The registry has **no default**. `resolve(plan, deadline=absolute_monotonic)` returns an exact `ResolvedLaunch` only after verifying retained registration, real no-symlink path identities, immutable checkout/commit, image import closure/code/config digest binding, isolated worker-auth reference and qualified network/egress binding. These are trusted installer/controller inputs, never task JSON or worker assertions. Resolving retained physical identity must remain possible after execution qualification expires or is revoked, so Stop can still act; current execution authority remains the operator's separate live qualification check. Returning a matching dataclass alone is not such qualification. Concrete registry installation and retained attestations remain root integration work.

`ResolvedLaunch` binds a canonical exact Plan, dedicated persistent role systemd slice, and either retained readonly checkout (tools) or fresh isolated worker home, per-launch relay directory, fixed brief spool and exact network ID (CLI). Private paths may not come from the model. Registry must verify real filesystem paths and artifact qualification on each resolution within the deadline. CLI auth home is intentionally writable only by the fresh worker identity for its own session state; it must not be the owner's home or an inherited sign-in.

Source-reviewed image environment allowlist: fixed PATH, LANG/LC_ALL=C.UTF-8, role HOME, PYTHONSAFEPATH=1, PYTHONDONTWRITEBYTECODE=1, tools PYTHONPATH=/app, retained Python3.12/13/14 patch-version and SHA256 metadata. Entries are exact, no duplicates, no arbitrary variable map. The actual image Config.Env must equal the registry's approved entries. Image volumes, OnBuild, exposed ports and active healthchecks refuse. Create specifies full entrypoint/arguments/environment, two nonroot IDs, bounded tmpfs/resource limits, no privileges/caps/restart/auto-remove, explicit masked/readonly proc/sys paths, private namespaces, no extra devices/groups/binds/ports/annotations and no Docker logging driver. Actual daemon inspect must match; an unrecognized normalization is a qualification failure, not an opportunity to drop checks.

CLI image entrypoint is `/opt/executor-tools/cli-gated-entrypoint` with NO appended arguments. After the original-process barrier it execs `/opt/executor-tools/cli-entrypoint`: the retained helper hardcodes the exact hardened CLI_ARGV and sealed-memfd stdin, reading only readonly `/run/research/brief.txt` (at most32768 UTF-8bytes, no NUL). Fresh worker auth HOME is mounted at `/work`, never the owner home. Tools image entrypoint is `/opt/executor-tools/tools-gated-entrypoint`, which passes the barrier then execs the full fixed TOOLS_ARGV, with empty Cmd and working directory `/work`, readonly `/checkout`, no network/auth/relay socket. Actual image entrypoint/Cmd/User/working directory must match these same fixed values. Host relay owns tools attach streams; the CLI sees only its per-launch `/run/research/bridge.sock`. These new task images are distinct from the earlier controller Dockerfile.

## Stream custodian v1

All methods receive an absolute monotonic deadline and must return/raise within it. A timed-out method is not permission to retry or create another stream. Custodian must be independently supervised and implement bounded buffers, output caps, capture from before start, exact original IDs and per-launch peer/cgroup authentication. No engine fake is supplied.

- `prepare(resolved, container_id, deadline=...)`: attach original streams before start. No Docker start, reconnect-triggered replacement or replay. Capture must already be active before this returns.
- `submit_brief(resolved, container_id, brief, deadline=...)`: once-only bounded private spool; no text in shell, environment, args or error messages. Spool must be immutable to the task and retained at the exact registered source inode/path before start.
- `status(container_id, deadline=...) -> StreamStatus`: binds container ID and canonical plan digest; `prepared/from_start/healthy/complete/truncated` are actual supervision evidence. For tools, health covers bounded protocol stdout plus stderr independently of CLI logs.
- `close_input(container_id, deadline=...)`: half-close only original tools stdin; preserve output drain; no signal, reattach, replay, start or ID change.
- `snapshot(container_id, limit, deadline=...) -> Capture`: bounded full CLI stdout/stderr and bound StreamStatus. Tail, rotation, dropped capture or lost original stream cannot count as complete.

CLI capture may be complete while the healthy tools process is still running, allowing the operator's bounded EOF grace. Once tools exits, its final drain must also be complete. Tool protocol bytes never become the published CLI answer. Bad/overflowed tools transport makes CLI logs incomplete/truncated. Real stream custodian and host relay are required dependencies; this candidate does not simulate them in production.

## Final execution-time guard

The engine requires the same trusted operator-consistent clock (`now`, `monotonic_ns`, `boot_id`), with no implicit wall-clock fallback. After image preflight for create and after registry/spool/attach/status work for start, it rereads the exact original allocation, verifies phase/ID/plan, then checks retained boot, until_wall and until_ns immediately before the side effect. Expiry while Stop is still false cannot create/start work. This is a last-moment check, not an atomic transaction with the external daemon; an already-dispatched start still follows original ambiguity/containment rules. Physical Stop and readback do not require a live lease and remain usable after expiry.

## Physical evidence and containment

Systemd/cgroupv2 host only. Each role needs a pre-existing root-owned persistent slice such as `minimoi-exec-cli.slice`, with no reuse while its original allocation is unresolved. The slice must outlive Docker's per-container scope. The engine captures boot UUID, exact cgroup2 mount identity, persistent parent device/inode, original PID/start ticks and exact `/docker-<container_id>.scope` membership after acknowledged start. It fsyncs immutable witnesses into a private operator-owned evidence directory; shared/exclusive bounded locks prevent readers seeing the temporary two-link publication window. A changed witness cannot overwrite the original.

A known Docker exit is separate from descendant-empty proof. Created never started, missing witness, fast exit before capture, changed boot/mount/inode, wrong original membership, removed parent, or populated parent yields no empty proof. `cgroup.events populated=0` on the same captured parent supplies recursive descendant emptiness; Running=false/Pid=0 alone never does. Capture brackets PID membership with start ticks to reject PID recycling. Actual Linux filesystem/mount/namespace checks still require host qualification. Persistent parent exclusivity and inability of the task to migrate host cgroups are qualification requirements.

Fast exits before capture remain unknown. A qualified startup gate may be needed to make successful original-process capture reliable before releasing real task work. This candidate does not invent capture for an already-exited PID. Unknown start acknowledgment remains the operator's existing irreversible ambiguity; the adapter never retries it. Stop uses exact inspected IDs and SIGKILL only, and its return is not proof. It does not remove containers, slices, logs or witnesses.

## Validation and remaining qualification

55 local tests pass (no skips): synthetic Docker inspect/state and explicit fake registry/custody, real private evidence files, synthetic kernel read cases. They cover configuration substitution, credentials/socket-related mount substitution, private namespaces, image environment/import defaults, original-ID lifecycle/no retry, missing capture, PID/cgroup/boot/parent binding, immutable durable witnesses and reader/writer publication race. Three answers of Docker 25 on cgroup v2 are accepted by name and nothing around them is relaxed: null for OomKillDisable, ReadOnly left out of a writable mount, and an empty NetworkID before the first start. They come from knowledge of the engine, not from a recorded run. They do not establish actual Docker field normalization, Linux cgroup/namespace isolation, stream/relay supervision, provider authentication, egress denial, image closure, watchdog timing or staging readiness.

Actual qualified Docker API version is an installer input. Historical staging Docker25 usually supports API1.44; fixture1.45 is only a synthetic transport value. Re-inventory rather than assuming version compatibility. Local filesystem fsync and required registry/custodian calls are not an OS-enforced Python sandbox; all timing bounds must be measured under the real supervised runtime.

Source references: [Docker Engine API](https://docs.docker.com/reference/api/engine/), [Linux cgroupv2 populated semantics](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#un-populated-notification). No live Docker/AWS/model calls were made for this implementation.

## Retained artifact registry and installer (candidate addendum)

`FilesystemRegistry(root=..., ownership=Store(...), kernel=LinuxCgroups(),
mounts=ReadOnlyCheckoutMount())` is a mandatory concrete dependency. It has no
permissive qualification setting. The operator retains sole launch/start and
allocation authority. `prepare(plan, deadline=...)` is called only by new-create,
after a canonical allocation and live-authority check. `resolve` never creates
or repairs paths, and remains usable for containment after lease expiry. An
interrupted preparation leaves a durable intent marker; missing or changed
paths are refused, never recreated. No create/start delivery is retried.

Installation is an explicit trusted installer operation, separate from worker
qualification. The utilities do not download, build images, mount filesystems,
copy credentials, sign in, or change host services:

1. Create a private operator-owned registry root (0700). `initialize` creates
   its private `profiles`, `checkouts`, `closures`, `workers`, `launches` stores.
2. `install_checkout` compares an exact local Git commit tree against a supplied
   uncompressed `git archive` byte stream. It validates every retained Git blob,
   executable bit, filename, total size and exact coverage. Retained files have
   one link, no symlinks, and readonly modes. No `.git` or live root credential
   homes are imported. Normal tracked test fixtures are supported. Limits are
   8,192 files, 512 MiB total and 16 MiB per file. Archive hashing/extraction uses
   bounded 64 KiB chunks, not a repository-sized RAM buffer.
3. Tracked symlinks require an explicit exact `omit_symlinks` tuple. Their
   original target bytes and Git blob IDs are validated, but never extracted.
   The manifest labels this a **declared projection**, records every omission,
   and binds a projection digest into the build receipt. No other omission is
   accepted. The target repository's `prototype-lab/projects/project-records-room-poc/`
   `contracts` and `static` aliases are such symlinks. Research-tool traversal
   already refuses symlinks; callers must select canonical retained file paths.
   A workload requiring those aliases must not be qualified for this projection.
4. An operator explicitly installs a readonly bind mount at the retained tree
   path, with no nested mounts. `seal_checkout` requires a real Linux readonly
   mount and revalidates all content before issuing its physical receipt.
   Runtime resolution checks the exact mount/source/root/filesystem/inode and
   complete file/directory metadata witness, including ctime, mtime, UID, mode,
   size, link count and inode, bracketed by matching mount/boot evidence. It
   does not cache an unverifiable mutable-tree hash. Root-owned private paths
   and a read-only worker mount are part of the threat boundary; this does not
   defend against a hostile privileged host administrator. Host filesystem
   semantics and timing must be independently qualified on staging.
5. `install_closure` retains exact code, config, relay-source and build receipt
   bytes by SHA256. Source manifests require an actual `source_root`; every
   declared source file is read without following symlinks, checked against its
   hash and retained privately. Runtime resolution checks the retained actual
   source bytes, exact bundle membership and manifest digest. A manifest alone
   is insufficient. The build receipt binds both immutable image IDs, all three
   source manifests, relay reference and checkout projection digest. The
   trusted build process must produce this receipt from actual build inputs;
   a manually asserted receipt is not proof of image contents. Docker image
   inspection still checks actual effective image configuration before create.
6. `register_worker` creates a new dedicated worker home, UID65531/mode0700,
   with a separate-sign-in provenance reference. A worker signs in separately
   into that home; it persists across tasks. No owner home or token copying is
   accepted. No auth contents are read or hashed. Home inode/UID proves path
   identity, not credential origin. Independent account provenance/live
   qualification is still required. Reuse by another unresolved allocation is
   explicitly rejected, in addition to the current one-active-allocation Store.
7. `register_profile` immutably binds an exact trusted Profile, checkout,
   closure references, approved image environment, qualified network ID and
   pre-existing dedicated systemd role-parent names. It validates real cgroupv2
   parents. Preparation pins each role's current boot/mount/parent inode; changed
   physical parents are refused. Original PID membership and later descendant
   emptiness still require the separate engine physical witness.

Per-launch paths are derived only from the canonical Store UUID. The readonly
brief spool is `launches/<uuid>/brief.txt`, outside its sibling `relay/` source,
so the container's `/run/research/brief.txt` mount cannot be overlaid by relay
contents. The stream custodian fills that same inode once, before start. Relay
contains only its qualified `bridge.sock` and an empty root 0444 `brief.txt`
mount target: Docker mounts the readonly relay directory first and cannot
create a mount point inside it, so the brief bind needs an existing file to
cover (staging proof, 5 Dec). Worker home is separate and stable.
The registry never creates task/result/grant/lease or retry authority.

Local tests use explicitly synthetic mount/kernel seams because macOS cannot
qualify Linux readonly bind mounts or cgroupv2. Real-size metadata measurements
are evidence about local traversal cost only, not staging qualification. Full
registry resolution must fit the engine's 500 ms inspect/readback and 2 second
mutation budgets under staging load, including closure parsing and Store IO.

## Original-process startup barrier (separate candidate delta)

The trusted registry adds `gate-cli/` and `gate-tools/` under the canonical
launch root. Each is root:root0755, contains only single-link `ready.fifo`
(root:role0620) and `release.fifo` (root:role0640), and is retained in the same
immutable launch physical manifest. No retry repairs or recreates these paths.
Each container receives only its role directory, readonly, at
`/run/executor-start`. No shared whole-launch directory is mounted.

The exact companion interface is `Gate.open(resolved, deadline=...)` and then
`wait_ready(deadline=...)`, `release_once()`, `wait_ack(deadline=...)`, context
cleanup. `ResolvedLaunch` supplies `gate_directory` and these immutable tuples:

- `gate_directory_identity=(device,inode,uid,gid,mode)`.
- `gate_ready_identity=(device,inode,uid,gid,mode,nlink)`.
- `gate_release_identity=(device,inode,uid,gid,mode,nlink)`.

Registry and Gate independently check actual directory/FIFO types; tuple data
cannot assert away the live inode/type/mode checks. The concrete Gate module is
required at start; missing dependency fails closed. Tests explicitly substitute
a synthetic Gate, never a product fallback.

The entire start uses one unchanged absolute two-second deadline. Stream/brief
preparation precedes Gate open and the single Docker start. The fixed gate helper
blocks workload execution. After READY, the engine captures the original PID,
start ticks, boot, cgroup parent and original membership, fsyncs PhysicalEvidence,
reads it back, recaptures the original process, and verifies healthy capture.
It then commits `gate_release_intent=True` in the existing role ownership row.
A second Store transaction rechecks exact original ID/spec/start, current boot,
wall/monotonic expiry, Stop/ambiguity/terminal state and prior release markers.
Only one already-open nonblocking five-byte GO write occurs inside that callback;
no daemon, registry, filesystem, attach or wait operation occurs there. This is
the explicit root-approved exception that orders release against Store Stop.
The transaction records `gate_release_sent=True`. Exact ACK is awaited outside
Store, followed by a final same-authority CAS for `gate_acknowledged=True`.

The three role fields are physical start subphases in the existing Store, not
new task/grant or retry authority. Once release intent is durable, there is no
rerelease. Partial writes, write errors, commit uncertainty and missing ACK
remain unknown under original ownership. A lost transaction after GO may leave
`gate_release_sent=False` even though a workload started; that flag must never
be interpreted as permission to retry. Stop still contains the original ID.
ACK may precede immediate successful exit: start does not require Running after
ACK, because the retained original-process witness now enables exit/descendant
verification. Gate handles close on every outcome.

Actual Linux readonly FIFO bind behavior, original PID across helper exec,
CLOEXEC/no-fork descriptor custody, nonroot role permissions and complete stream
capture still need physical qualification. Cold startup, durable fsync and full
registry checks must fit two seconds without raising the deadline. The new
image entrypoints/config/profile closure must be built and independently
qualified. This candidate refuses older ungated launch manifests: do not
replace an adapter while an earlier-profile allocation is unresolved.
