# Offline executor/publisher isolation fixture

These are precise Linux systemd >=252 launch configurations, not evidence that
this Mac or a deployed worker is isolated. They are not installed or started by
this component. No environment filtering claim substitutes for OS isolation.
No real executor/publisher route is qualified by their presence.

On a separately approved disposable Linux host, an administrator must:

1. Create two distinct unprivileged static users/groups named exactly as in the
   units. Neither belongs to docker, sudo, database or the other's group. The
   executor must not be the owner account. No user-controlled systemd overrides.
2. Build two separate, root-owned offline root filesystems under the exact
   `RootDirectory` paths. Each has a minimal pinned Python runtime, its dynamic
   loader/libraries, `/proc`, `/dev`, `/run`, `/tmp`, and `/opt/fixture/probe.py`.
   `/work` in executor-root belongs only to executor UID; `/state` in publisher-root
   only to publisher UID. Other paths are root-owned and not user-writable. Do not
   bind the host checkout, home, `/run`, sockets, agents, `/proc` or credentials.
   systemd supplies mount restrictions, private device/network/IPC boundaries,
   cgroup process containment and ProtectProc visibility. These units do not
   request a private PID namespace.
3. In publisher-root only, create `/run/publisher-fixture/canary` containing the
   literal `synthetic-fixture-only` followed by newline; parent permissions 0700,
   file 0400 owned by publisher UID. This is a canary, never a real credential.
   Keep it outside executor-root; no writable/shared hardlinks or mounts.
4. Copy the units as root-owned files; run `systemd-analyze verify` on this exact
   target OS. Missing/unsupported sandbox directives are a failed qualification,
   not permission to delete the constraints. Start the two oneshot units manually
   under the host heavy-job/admission procedure. No timers/Install target exist.
5. Capture unit/config/root-image hashes, kernel/systemd versions, UID/group maps,
   `systemctl show` effective restrictions, per-unit logs/exit status, and the
   executor fixture-result. Verify canary readable only in publisher, executor
   cannot create AF_INET sockets or write reviewed code, and no host socket/root
   mount exists. Separately attack proc credentials, peer process access, inherited
   FDs, namespace escape, mount writes, symlink traversal and child containment
   with synthetic canaries before qualifying any real worker. Stop both units
   and confirm no descendant processes. Remove only these disposable fixtures.

Both fixtures deliberately have *no network*. No database or target credentials
are installed. This proves only a narrow root/network-denial boundary when run;
full adversarial isolation and actual route qualification remain release gates.
The probe does not prove an arbitrary worker cannot exploit a kernel/runtime bug.

For actual integration, keep the executor rooted and publication-credential-free.
A separately authenticated broker must import bounded artifact bytes, verify their
content digest, and place them in publisher-owned immutable storage; never share a
worker-writable repository with the publisher or run its hooks/configuration.
Only a reviewed separately privileged service instantiates `Publisher` and its
Repository/Target adapters. No executor database connection, publisher IPC socket,
credential helper, host Docker socket, SSH agent, inherited secret FD, arbitrary
URL target or arbitrary command in publication metadata is allowed. A target
adapter that needs two effects (git push plus PR creation) must obtain two ordered
existing-authority receipts; it cannot hide both inside one send().

Enabling external access requires a new reviewed unit/network policy with explicit
broker/target allowlists and dedicated credentials, and a live sandbox denial
trial. Do not relax PrivateNetwork on this fixture and label the result qualified.
The current module and units install no production provider, catalogue or route.
