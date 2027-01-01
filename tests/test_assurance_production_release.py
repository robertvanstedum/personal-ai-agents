"""Active production release path keeps Assurance only when the overlay is on."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCOPED = (ROOT / "scripts/operations/deploy_scoped_release.sh").read_text()
WORKFLOW = (ROOT / ".github/workflows/deploy.yml").read_text()
PROD = (ROOT / "docker-compose.prod.yml").read_text()


def test_default_production_compose_has_no_assurance_service():
    assert "assurance" not in PROD
    assert "assurance" not in WORKFLOW.split("ALL_SERVICES", 1)[0]


def test_scoped_release_loads_overlay_builds_matching_revision_and_retains_worker():
    assert 'ASSURANCE_LAYER=/opt/minimoi/docker-compose.assurance.prod.yml' in SCOPED
    assert 'COMPOSE+=(-f "$ASSURANCE_LAYER")' in SCOPED
    assert SCOPED.index('COMPOSE+=(-f "$ASSURANCE_LAYER")') < SCOPED.index('"${COMPOSE[@]}" pull')
    assert "assurance source commit does not match this release" in SCOPED
    assert "assurance worker left off" in SCOPED
    assert "container_name: minimoi-assurance" in (ROOT / "docker-compose.assurance.prod.yml").read_text()
    assert "org.opencontainers.image.revision" in SCOPED
    assert '"${COMPOSE[@]}" up -d --no-deps --remove-orphans "${SERVICES[@]}"' in SCOPED
    assert '"${COMPOSE[@]}" --profile assurance up -d --no-deps --wait --wait-timeout 75 assurance' in SCOPED
    assert "profiles: [assurance]" in (ROOT / "docker-compose.assurance.prod.yml").read_text()
    assert SCOPED.index('"${COMPOSE[@]}" up -d --no-deps --remove-orphans') < SCOPED.index(
        '"${COMPOSE[@]}" --profile assurance up -d --no-deps --wait --wait-timeout 75 assurance'
    )
    deploy = (ROOT / "scripts/deploy.sh").read_text()
    assert '"${COMPOSE[@]}" up -d --remove-orphans' in deploy
    assert '"${COMPOSE[@]}" --profile assurance up -d --no-deps --wait --wait-timeout 75 assurance' in deploy
    assert deploy.index('"${COMPOSE[@]}" up -d --remove-orphans') < deploy.index(
        '"${COMPOSE[@]}" --profile assurance up -d --no-deps --wait --wait-timeout 75 assurance'
    )


def test_workflow_supplies_matching_source_only_when_overlay_is_on():
    assert "Supply Assurance source when the overlay is on" in WORKFLOW
    assert "scripts/operations/assurance_source_bundle.py" in WORKFLOW
    assert "ASSURANCE_OVERLAY=on" in WORKFLOW
    assert "/opt/minimoi/scripts/assurance_source_install.sh" in WORKFLOW
    assert "scripts/operations/deploy_scoped_release.sh" in WORKFLOW
    section = WORKFLOW.split("- name: Supply Assurance source when the overlay is on", 1)[1].split(
        "- name: Deploy on EC2", 1
    )[0]
    assert ".env" not in section
    assert "Assurance overlay query failed" in section
    assert "Assurance overlay check failed" in section
    assert "tar -xzf /tmp/assurance-source.tgz --no-same-owner -C /opt/minimoi" not in section
    assert "grep -q 'ASSURANCE_OVERLAY=on' ||" not in section
    assert "assurance_source_install.sh /tmp/assurance-source.tgz $DIGEST" in section
    assert "assurance-build/" in SCOPED
    assert "/opt/minimoi/assurance-source.commit" not in SCOPED


def test_source_bundle_records_the_release_commit(tmp_path):
    out = tmp_path / "assurance-source.tgz"
    commit = "a" * 40
    digest = subprocess.check_output(
        [sys.executable, str(ROOT / "scripts/operations/assurance_source_bundle.py"), "--commit", commit, "--out", str(out)],
        cwd=ROOT,
        text=True,
    ).strip()
    assert len(digest) == 64
    listing = subprocess.check_output(["tar", "-tzf", str(out)], text=True)
    assert "docker/Dockerfile.assurance" in listing
    assert "services/assurance/host.py" in listing
    assert "core/assurance_host.py" in listing
    assert "assurance-source.commit" in listing
    extracted = subprocess.check_output(["tar", "-xOzf", str(out), "assurance-source.commit"], text=True)
    assert extracted.strip() == commit


def _block(start, end="\nfi\n"):
    i = SCOPED.index(start)
    return SCOPED[i : SCOPED.index(end, i) + len(end)]


def test_overlay_blocks_retain_worker_on_unrelated_release_and_rollback(tmp_path):
    layer = tmp_path / "docker-compose.assurance.prod.yml"
    layer.write_text("services: {}\n")
    calls = tmp_path / "calls"
    include = _block("# Service Assurance's production layer", "\n# MINIMOI_PARTNERSHIP").replace(
        "/opt/minimoi/docker-compose.assurance.prod.yml", str(layer)
    )
    retain = _block("# Service Assurance worker stays with the overlay", "\n# The production Vault Ask")
    commit = "b" * 40
    build = tmp_path / "assurance-build" / commit
    build.mkdir(parents=True)
    (build / "assurance-source.commit").write_text(commit + "\n")
    (tmp_path / "assurance-build" / "current").write_text(commit + "\n")
    retain = retain.replace("${MINIMOI_ROOT:-/opt/minimoi}", str(tmp_path))
    script = f"""
set -euo pipefail
REGISTRY="registry.example/minimoi"
IMAGE_TAG="newtag"
COMPOSE=(compose)
ASSURANCE_READY=1
assurance_leave_off() {{ echo "assurance worker left off: $1" >&2; }}
compose() {{ printf 'compose %s\\n' "$*" >> "{calls}"; }}
docker() {{
  printf 'docker %s\\n' "$*" >> "{calls}"
  if [[ "$1" == inspect && "$*" == *".Image"* ]]; then echo "sha256:built"; fi
  if [[ "$1" == inspect && "$*" == *"State.Running"* ]]; then echo "true"; fi
  if [[ "$1" == inspect && "$*" == *"Health"* ]]; then echo "healthy"; fi
  if [[ "$1" == image ]]; then echo "sha256:built"; fi
}}
SERVICES=(german)
{include}
printf '%s\\n' "${{COMPOSE[@]}}" >> "{calls}.compose"
IMAGE_TAG="oldtag"
{retain}
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    recorded = (tmp_path / "calls.compose").read_text()
    assert str(layer) in recorded
    logged = calls.read_text()
    assert "--profile assurance up -d --no-deps --wait --wait-timeout 75 assurance" in logged


def _bundle(folder, commit, extra=None, omit=()):
    import hashlib
    import io
    import tarfile

    members = {
        "docker/Dockerfile.assurance": "FROM scratch\n",
        "services/assurance/keep.py": "KEEP = 1\n",
        "core/assurance_host.py": "HOST = 1\n",
        "assurance-source.commit": commit + "\n",
    }
    if extra:
        members.update(extra)
    for name in omit:
        members.pop(name, None)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, text in members.items():
            payload = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))
    blob = buffer.getvalue()
    path = folder / f"{commit[:8]}.tgz"
    path.write_bytes(blob)
    return path, hashlib.sha256(blob).hexdigest()


def test_clean_revision_directory_drops_a_removed_file_and_can_return_to_a(tmp_path):
    import os

    install = ROOT / "scripts/operations/assurance_source_install.sh"
    commit_a = "a" * 40
    commit_b = "b" * 40
    bundle_a, digest_a = _bundle(tmp_path, commit_a, extra={"services/assurance/doomed.py": "GONE = 1\n"})
    bundle_b, digest_b = _bundle(tmp_path, commit_b)
    env = {**os.environ, "MINIMOI_ROOT": str(tmp_path)}

    def run(bundle, digest, commit):
        return subprocess.run(
            ["bash", str(install), str(bundle), digest, commit],
            capture_output=True,
            text=True,
            env=env,
        )

    first = run(bundle_a, digest_a, commit_a)
    assert first.returncode == 0, first.stderr
    dest_a = tmp_path / "assurance-build" / commit_a
    dest_b = tmp_path / "assurance-build" / commit_b
    assert (dest_a / "services/assurance/doomed.py").is_file()
    assert (tmp_path / "assurance-build" / "current").read_text().strip() == commit_a

    overlay = tmp_path / "overlay-a"
    overlay.mkdir()
    subprocess.check_call(["tar", "-xzf", str(bundle_a), "-C", str(overlay)])
    subprocess.check_call(["tar", "-xzf", str(bundle_b), "-C", str(overlay)])
    assert (overlay / "services/assurance/doomed.py").is_file()

    second = run(bundle_b, digest_b, commit_b)
    assert second.returncode == 0, second.stderr
    assert (dest_b / "services/assurance/keep.py").is_file()
    assert not (dest_b / "services/assurance/doomed.py").exists()
    assert (dest_a / "services/assurance/doomed.py").is_file()
    assert (dest_b / "assurance-source.sha256").read_text().strip() == digest_b
    assert (tmp_path / "assurance-build" / "current").read_text().strip() == commit_b

    refused = run(bundle_a, "0" * 64, commit_a)
    assert refused.returncode != 0
    assert (dest_a / "services/assurance/doomed.py").is_file()

    rolled = run(bundle_a, digest_a, commit_a)
    assert rolled.returncode == 0, rolled.stderr
    assert (dest_a / "services/assurance/doomed.py").is_file()
    assert (dest_a / "assurance-source.commit").read_text().strip() == commit_a
    assert (tmp_path / "assurance-build" / "current").read_text().strip() == commit_a


def test_absent_overlay_leaves_compose_unchanged(tmp_path):
    missing = tmp_path / "missing-assurance.yml"
    include = _block("# Service Assurance's production layer", "\n# MINIMOI_PARTNERSHIP").replace(
        "/opt/minimoi/docker-compose.assurance.prod.yml", str(missing)
    )
    script = f"""
set -euo pipefail
COMPOSE=(compose -f prod.yml)
{include}
printf '%s\\n' "${{COMPOSE[@]}}"
{_block("# Service Assurance worker stays with the overlay", chr(10) + "# The production Vault Ask")}
echo RETAINED
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "assurance" not in result.stdout
    assert "RETAINED" in result.stdout


def test_worker_start_failure_does_not_fail_an_unrelated_release(tmp_path):
    retain = _block("# Service Assurance worker stays with the overlay", "\n# The production Vault Ask")
    layer = tmp_path / "docker-compose.assurance.prod.yml"
    layer.write_text("services: {}\n")
    script = f"""
set -euo pipefail
ASSURANCE_LAYER="{layer}"
ASSURANCE_READY=1
REGISTRY="registry.example/minimoi"
IMAGE_TAG="newtag"
COMPOSE=(compose)
assurance_leave_off() {{ echo "assurance worker left off: $1" >&2; }}
compose() {{
  if [[ "$*" == *"assurance"* ]]; then return 1; fi
  return 0
}}
docker() {{ return 0; }}
{retain}
echo RELEASE_CONTINUED
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "RELEASE_CONTINUED" in result.stdout
    assert "assurance worker left off" in result.stderr


def test_full_release_starts_the_worker_only_after_the_rest(tmp_path):
    deploy = (ROOT / "scripts/deploy.sh").read_text()
    start = deploy.index('echo "=== Restarting containers ==="')
    block = deploy[start:deploy.index('echo "=== Pruning old images ==="')]
    layer = tmp_path / "docker-compose.assurance.prod.yml"
    layer.write_text("services: {}\n")
    script = f"""
set -euo pipefail
ASSURANCE_LAYER="{layer}"
ASSURANCE_READY=0
ECR="registry.example/minimoi"
MINIMOI_IMAGE_TAG="newtag"
COMPOSE=(compose)
compose() {{
  if [[ "$*" == *"assurance"* ]]; then echo STARTED_WORKER; return 1; fi
  echo STARTED_REST
  return 0
}}
docker() {{ return 0; }}
{block}
echo RELEASE_CONTINUED
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "STARTED_REST" in result.stdout
    assert "STARTED_WORKER" not in result.stdout
    assert "RELEASE_CONTINUED" in result.stdout
    assert "assurance worker left off" in result.stderr


def test_both_release_paths_require_health_and_continue_when_unavailable(tmp_path):
    full = (ROOT / "scripts/deploy.sh").read_text()
    layer = tmp_path / "overlay.yml"
    layer.touch()
    for source, start, stop in (
        (full, 'if [[ -n "${ASSURANCE_LAYER:-}"', 'echo "=== Pruning old images ==="'),
        (SCOPED, "# Service Assurance worker stays", "# The production Vault Ask"),
    ):
        block = source[source.rindex(start):source.rindex(stop)]
        for state in ("healthy", "starting", "none", "unhealthy", "timeout"):
            script = """
set -euo pipefail
exec 3>&1
ASSURANCE_LAYER="$1"
ASSURANCE_READY=1
state="$2"
ECR=registry.example
REGISTRY=registry.example/minimoi
IMAGE_TAG=fixture
MINIMOI_IMAGE_TAG=fixture
COMPOSE=(compose)
compose() {
    [[ "$*" == *"--wait --wait-timeout 75"* && "$state" != timeout ]]
}
assurance_leave_off() { echo STOPPED; }
docker() {
    case "$*" in
      stop*) echo STOPPED >&3 ;;
      *Health*) echo "$state" ;;
      *Running*) echo true ;;
      *Image*|image*) echo sha256:fixture ;;
      *) return 1 ;;
    esac
}
""" + block + "\necho CONTINUED"
            run = subprocess.run(["bash", "-c", script, "probe", str(layer), state],
                                 text=True, capture_output=True, timeout=5)
            assert run.returncode == 0 and "CONTINUED" in run.stdout, (state, run.stderr)
            assert ("STOPPED" in run.stdout) == (state != "healthy"), (state, run.stdout)
