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
    assert "org.opencontainers.image.revision" in SCOPED
    assert '"${COMPOSE[@]}" up -d --no-deps --remove-orphans "${SERVICES[@]}"' in SCOPED
    assert '"${COMPOSE[@]}" up -d --no-deps assurance' in SCOPED
    assert SCOPED.index('"${COMPOSE[@]}" up -d --no-deps --remove-orphans') < SCOPED.index(
        '"${COMPOSE[@]}" up -d --no-deps assurance'
    )


def test_workflow_supplies_matching_source_only_when_overlay_is_on():
    assert "Supply Assurance source when the overlay is on" in WORKFLOW
    assert "scripts/operations/assurance_source_bundle.py" in WORKFLOW
    assert "ASSURANCE_OVERLAY=on" in WORKFLOW
    assert "scripts/operations/deploy_scoped_release.sh" in WORKFLOW
    section = WORKFLOW.split("- name: Supply Assurance source when the overlay is on", 1)[1].split(
        "- name: Deploy on EC2", 1
    )[0]
    assert ".env" not in section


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
    include = _block("# Service Assurance's production layer").replace(
        "/opt/minimoi/docker-compose.assurance.prod.yml", str(layer)
    )
    retain = _block("# Service Assurance worker stays with the overlay")
    commit = tmp_path / "assurance-source.commit"
    commit.write_text("b" * 40 + "\n")
    retain = retain.replace("${MINIMOI_ROOT:-/opt/minimoi}/assurance-source.commit", str(commit))
    script = f"""
set -euo pipefail
REGISTRY="registry.example/minimoi"
IMAGE_TAG="newtag"
COMPOSE=(compose)
compose() {{ printf 'compose %s\\n' "$*" >> "{calls}"; }}
docker() {{
  printf 'docker %s\\n' "$*" >> "{calls}"
  if [[ "$1" == inspect ]]; then echo "registry.example/minimoi/assurance:$IMAGE_TAG"; fi
  if [[ "$1" == image ]]; then echo "{'b' * 40}"; fi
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
    assert "up -d --no-deps assurance" in logged


def test_absent_overlay_leaves_compose_unchanged(tmp_path):
    missing = tmp_path / "missing-assurance.yml"
    include = _block("# Service Assurance's production layer").replace(
        "/opt/minimoi/docker-compose.assurance.prod.yml", str(missing)
    )
    script = f"""
set -euo pipefail
COMPOSE=(compose -f prod.yml)
{include}
printf '%s\\n' "${{COMPOSE[@]}}"
{_block("# Service Assurance worker stays with the overlay")}
echo RETAINED
"""
    result = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "assurance" not in result.stdout
    assert "RETAINED" in result.stdout
