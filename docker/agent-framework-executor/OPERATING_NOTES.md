# Dedicated subscription executor candidate (not deployed)

This is a separate executor image, not the partnership worker or a replacement
portal/CoS. It is not yet qualified for live work. Default HostRuntime keeps this
adapter disabled; an additional hard-coded invocation gate remains closed even with
the explicit research profile. Integration must supply independently verified
credential isolation before a reviewed code change can open it. No environment
variable or caller assertion opens this gate.
Every invoked real task currently retains unknown usage, reports descendants
unconfirmed, and cannot report trustworthy completed status. A successful Claude
JSON result is therefore interrupted. Build and all API routes remain refused.

The operator must supply a locally retained Linux x86_64 CLI binary at
`vendor/claude` and a digest-pinned, locally available base with Python 3.12, git,
and the existing runtime dependencies. Record both hashes, CLI version, source
manifest, config hash, auth method (never token/account details) and image ID.
No installer, download, registry pull or existing MC/CoS authentication is part of
this recipe. An installed Mac venv is not a Linux build artifact.

After review, root alone can build from repository root using the adjacent
Dockerfile-specific ignore file:

```sh
docker image inspect "$BASE_IMAGE"
docker build --pull=false --network=none --build-arg BASE_IMAGE="$BASE_IMAGE" \
  -f docker/agent-framework-executor/Dockerfile -t init0024-executor:candidate .
```

BASE_IMAGE must be an exact local `sha256:` image ID, verified before build;
record the resulting immutable image ID rather than using the tag for execution.
The build context allows only source and the one retained binary; inspect its
allowlisted JSON inputs for secrets before building. Do not build large layers
on staging without the root operator's resource preflight.

Create a **new dedicated** auth volume owned by UID/GID 65531, never a bind mount
of an owner's home, worker home, Docker socket, app data, or credentials. Manual
sign-in is a separate interactive disposable container with only this volume:

```sh
docker run --rm -it --pull=never --user 65531:65531 --read-only \
  --cap-drop=ALL --security-opt=no-new-privileges --pids-limit=64 \
  --memory=256m --memory-swap=256m --cpus=0.5 \
  --tmpfs /tmp:rw,nosuid,nodev,noexec,size=32m \
  --mount type=volume,src=init0024-executor-auth,dst=/home/executor \
  --network "$REVIEWED_LOGIN_NETWORK" --entrypoint /opt/claude/claude \
  "$EXECUTOR_IMAGE_ID" auth login
```

The operator must first provision this fresh volume's ownership without copying
credentials. Select subscription login, never `--console`, API keys, OAuth-token
environment injection, or auth helpers. Run `auth status` locally and validate
`loggedIn: true`, `authMethod: claude.ai`; do not retain full account output.
Login networking requires separately reviewed egress; no permissive default
network is supplied. Do not pass the dispatcher token to the login container.

Runtime host JSON uses existing `minimoi.host.v1`: roles worker only, actor
claude-code only, scope research only, service_manager container, principal and
environment matching the existing dispatcher, concurrency 1, offline scope none,
HTTPS authority door with its allowlisted endpoint and existing values file,
interpreter /usr/local/bin/python 3.12, exact CLI path /opt/claude/claude and SHA256.
The schema's legacy keychain credential_ref is a label only in this explicit
profile; `--executor-token-file` reads an owned mode0600 regular file instead.
No DSN transport is permitted. Pin the bundle digest and retained exact-commit
repository mirror. The profile does not fetch remotes. Mount config/mirror read
only; separate /state and /work volumes hold the journal and temporary checkout.
The short `/run/executor/door-token` is a separately enrolled worker credential,
not a publisher credential. Root must qualify that credential boundary: the
current shared-UID runner/CLI process setup does not prove OS denial of its read.
CLI Read denials alone are not a security boundary. Do not activate until proved.

Before live runtime, qualify the exact image/config on Linux: provider and door
allowlist, metadata/other egress denied, no privileged/host/socket mounts,
nonroot identity, auth paths and door token unreadable by research tools, cgroup
termination including setsid descendants, deadlines/output/pids/memory caps,
restart with durable unknown usage, and no publication credentials. Run with
--network=none until approved egress exists. Runtime caps are the login caps above;
aggregate simultaneous containers must remain below 512MiB. Do not run login and
runtime concurrently against the auth volume. The earlier generic isolation
fixture is useful evidence, not proof for this exact credentialed executor.

Official CLI reference: https://code.claude.com/docs/en/cli-reference
Permission rules: https://code.claude.com/docs/en/permissions
`--max-budget-usd` is estimated and can overshoot invoice cost; it does not prove
the owner's strict USD caps. This adapter uses bounded elapsed minutes only.
