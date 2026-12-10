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
