"""No compose file binds a path from inside a folder Master Craftsman's container can write.

Docker resolves a bind source on the host each time a container starts, links included. A path below a writable
mount can be replaced from inside the container, so only the mounted folder itself is a safe source. A folder that
is wanted under a second name gets a link inside the image instead (`/minimoi/prototype-lab`).
"""
import posixpath
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILES = sorted(p.name for p in ROOT.glob("docker-compose*.yml"))
# The files that define Master Craftsman's own container: their writable binds are the folders to stay out of.
MC_FILES = ("docker-compose.mc.prod.yml", "docker-compose.mc-1-2-production.yml", "docker-compose.mc-agent.dev.yml")


def _expand(path):
    """The default a compose variable stands for, so the same folder compares equal across files."""
    path = re.sub(r"\$\{MINIMOI_ROOT(?::[-?][^}]*)?\}|\$MINIMOI_ROOT\b", "/opt/minimoi", path)
    path = re.sub(r"\$\{HOME\}|\$HOME\b", "~", path)
    path = re.sub(r"\$\{\w+:?-([^}]*)\}", r"\1", path)          # any other variable: its default, when it has one
    return re.sub(r"^//+", "/", posixpath.normpath(path))


def _binds(name):
    """(service, source, read_only) for every host path a compose file mounts."""
    compose = yaml.safe_load((ROOT / name).read_text())
    # A named volume that is really a bind (driver_opts) counts as the host path it stands for.
    named = {key: spec["driver_opts"]["device"] for key, spec in (compose.get("volumes") or {}).items()
             if "bind" in str(((spec or {}).get("driver_opts") or {}).get("o", ""))}
    for service, spec in (compose.get("services") or {}).items():
        for volume in spec.get("volumes") or []:
            if isinstance(volume, dict):
                source, read_only = volume.get("source", ""), bool(volume.get("read_only"))
                if volume.get("type") != "bind" and source not in named:
                    continue
            else:
                parts = re.split(r":(?![-?])", volume)       # not the colon inside ${VAR:-default} or ${VAR:?why}
                source, read_only = parts[0], len(parts) > 2 and "ro" in parts[2].split(",")
                if source not in named and not source.startswith(("/", "$", ".", "~")):
                    continue
            yield service, _expand(named.get(source, source)), read_only


MC_WRITABLE = sorted({source for name in MC_FILES for service, source, read_only in _binds(name)
                      if service == "mc-agent" and not read_only})


def test_the_writable_folders_were_found():
    assert "/opt/minimoi/mc/repo" in MC_WRITABLE and "~/minimoi-mc-repo-main" in MC_WRITABLE


@pytest.mark.parametrize("name", COMPOSE_FILES)
def test_no_bind_source_inside_a_folder_master_craftsman_can_write(name):
    inside = [(service, source) for service, source, _ in _binds(name)
              if any(source.startswith(folder + "/") for folder in MC_WRITABLE)]
    assert not inside, f"{name}: bind the folder itself and link inside the image instead: {inside}"


@pytest.mark.parametrize("dockerfile", ["docker/Dockerfile.cos-agent-a", "docker/mc-agent-container/Dockerfile"])
def test_both_images_keep_the_prototype_lab_path_as_a_link(dockerfile):
    lines = (ROOT / dockerfile).read_text().splitlines()
    commands = "\n".join(line for line in lines if not line.lstrip().startswith("#"))
    assert "ln -s repo/prototype-lab /minimoi/prototype-lab" in commands


@pytest.mark.parametrize("spelled", [
    "/opt/minimoi/mc/repo/x", "${MINIMOI_ROOT}/mc/repo/x", "$MINIMOI_ROOT/mc/repo/x", "/opt/minimoi//mc/./repo/x/",
    "//opt/minimoi/mc/repo/x", "${LAB_DIR:-/opt/minimoi/mc/repo/x}"])
def test_other_spellings_of_a_path_compare_equal(spelled):
    assert _expand(spelled) == "/opt/minimoi/mc/repo/x"


# Chief of Staff writes data/ and docs/, where other mounts have their sources. Linux refuses to move or replace a
# mount point, so each such source, and each folder above it, is also its own mount in CoS's container. The local
# docker-compose.yml, for a developer's own machine, is left out.
STAGING_FILES = [n for n in COMPOSE_FILES if n.startswith("docker-compose.staging") or n == "docker-compose.records.yml"]
PROD_FILES = [n for n in COMPOSE_FILES if n not in STAGING_FILES and n != "docker-compose.yml"]
SHARED = ("/opt/minimoi/data/", "/opt/minimoi/docs/")


def _cos_pins(*names):
    """Host sources CoS mounts at their own place under /minimoi. A read-only one pins its path as well (a mounted
    path cannot be moved or replaced, whatever its mode): the tutors' data is mounted that way."""
    pins = set()
    for name in names:
        for volume in yaml.safe_load((ROOT / name).read_text())["services"].get("cos-agent-a", {}).get("volumes") or []:
            if isinstance(volume, dict):
                source, target = volume.get("source", ""), volume.get("target", "")
                read_only = bool(volume.get("read_only"))
            else:
                parts = re.split(r":(?![-?])", volume)
                source, target, read_only = parts[0], parts[1], len(parts) > 2 and "ro" in parts[2].split(",")
            if _expand(source) == target.replace("/minimoi", "/opt/minimoi", 1):
                pins.add(_expand(source))
    return pins


def _unpinned(files, pins):
    missing = set()
    for name in files:
        for _service, source, _read_only in _binds(name):
            top = next((t for t in SHARED if source.startswith(t)), None)
            if not top:
                continue
            parts = source[len(top):].split("/")
            missing |= {top + "/".join(parts[:i]) for i in range(1, len(parts) + 1)} - pins
    return sorted(missing)


def test_every_mounted_path_under_data_and_docs_is_pinned_for_chief_of_staff():
    assert _unpinned(PROD_FILES, _cos_pins("docker-compose.prod.yml")) == []


def test_staging_pins_its_own_mounted_paths_too():
    assert _unpinned(STAGING_FILES, _cos_pins("docker-compose.prod.yml", "docker-compose.staging.yml")) == []


def test_the_pin_check_notices_a_missing_folder_above_a_source():
    pins = _cos_pins("docker-compose.prod.yml") - {"/opt/minimoi/data/guild"}
    assert "/opt/minimoi/data/guild" in _unpinned(PROD_FILES, pins)


def test_a_pinned_file_is_never_made_by_docker():
    """A missing file source must fail the start, not become a folder."""
    for volume in yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())["services"]["cos-agent-a"]["volumes"]:
        text = volume if isinstance(volume, str) else volume["source"]
        if re.search(r"\.jsonl?(:|$)", text.split(":/minimoi")[0]):
            assert isinstance(volume, dict) and volume["bind"] == {"create_host_path": False}, volume


def test_the_tutors_data_is_read_only_for_chief_of_staff():
    """She reads it; a save goes through the tutor tool, which the tutor's own service checks and records."""
    volumes = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())["services"]["cos-agent-a"]["volumes"]
    for domain in ("german", "portuguese"):
        assert [v for v in volumes if isinstance(v, str) and v.endswith(f":/minimoi/data/{domain}:ro")], domain
        assert not [v for v in volumes if isinstance(v, str) and v.endswith(f":/minimoi/data/{domain}")], domain
