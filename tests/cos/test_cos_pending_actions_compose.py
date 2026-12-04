"""Chief of Staff's items saved for the owner's approval (#770) survive a recreate (4 Dec 2026).

core/pending_actions/roots.cos_store keeps them in COS_VOICE_DIR's parent + /pending-actions. Until now that folder was
the scheduler's own filesystem in production and on staging, so every recreate lost her waiting items. The production
file mounts ${MINIMOI_ROOT}/cos_pending_actions there; staging takes the same file plus its overlays. Like her voice
folder, no mount of her runtime (cos-agent-a) reaches it, and the daily backup names it. No Docker is run."""
from __future__ import annotations

import posixpath
import re
from pathlib import Path

import yaml

from core.pending_actions.roots import cos_store

REPO = Path(__file__).resolve().parents[2]
PROD = REPO / "docker-compose.prod.yml"
LAYER = REPO / "docker-compose.minimoi-1-2-production.yml"
ROOT = "/opt/minimoi"
HOST = ROOT + "/cos_pending_actions"
LINE = "${MINIMOI_ROOT:-/opt/minimoi}/cos_pending_actions:/app/data/pending-actions"


def services(path):
    return yaml.safe_load(path.read_text()).get("services") or {}


def sources(service):
    out = []
    for volume in service.get("volumes") or []:
        text = (volume.get("source") or "") if isinstance(volume, dict) else str(volume)
        for form in ("${MINIMOI_ROOT:-/opt/minimoi}", "${MINIMOI_ROOT}"):
            text = text.replace(form, ROOT)
        if text.startswith("${MINIMOI_ROOT:?"):
            text = ROOT + text[text.index("}") + 1:]
        source = text.split(":", 1)[0]
        if source.startswith("/"):
            out.append(posixpath.normpath(source))
    return out


def targets(service):
    out = []
    for volume in service.get("volumes") or []:
        if isinstance(volume, dict):
            out.append(volume.get("target"))
        else:
            parts = str(volume).split("}", 1)[-1].split(":") if str(volume).startswith("${") else str(volume).split(":")
            out.append(parts[1] if len(parts) > 1 else None)
    return out


def reaches(source, target=HOST):
    return target == source or target.startswith(source.rstrip("/") + "/")


def voice_dirs():
    """Every COS_VOICE_DIR the scheduler is given, in the production file and the 1.2 production layer."""
    found = []
    for path in (PROD, LAYER):
        env = services(path).get("cos-scheduler", {}).get("environment") or {}
        items = env.items() if isinstance(env, dict) else (e.split("=", 1) for e in env if "=" in e)
        found += [value for key, value in items if key == "COS_VOICE_DIR"]
    return found


def test_the_scheduler_mounts_the_folder_her_store_writes_to():
    dirs = voice_dirs()
    assert dirs and set(dirs) == {"/app/data/cos-voice"}
    store_root = str(cos_store("/app/data/cos-voice").root)
    assert store_root == "/app/data/pending-actions"
    scheduler = services(PROD)["cos-scheduler"]
    assert LINE in scheduler["volumes"]
    assert store_root in targets(scheduler)


def test_only_the_scheduler_reaches_it_and_never_her_runtime_in_production_or_staging():
    prod = services(PROD)
    others = {name for name, svc in prod.items() if name != "cos-scheduler" and any(reaches(s) for s in sources(svc))}
    assert others == set()
    for path in [PROD, LAYER, *sorted(REPO.glob("docker-compose.staging*.yml"))]:
        agent = services(path).get("cos-agent-a") or {}
        assert not [s for s in sources(agent) if reaches(s)], path.name
    assert ROOT + "/data" in sources(prod["cos-agent-a"]) and not reaches(ROOT + "/data")


def test_no_staging_overlay_replaces_the_mount():
    """Staging is docker-compose.prod.yml plus overlays (scripts/staging/lib.sh). Compose merges volume lists by target,
    so an overlay that mounted something else at /app/data/pending-actions would take her items away again."""
    for path in sorted(REPO.glob("docker-compose.staging*.yml")):
        scheduler = services(path).get("cos-scheduler") or {}
        assert "/app/data/pending-actions" not in targets(scheduler), path.name


def test_the_daily_backups_name_it():
    local = (REPO / "scripts" / "backup_local.sh").read_text()
    assert re.search(r'^rsync_path "/opt/minimoi/cos_pending_actions/"\s+"cos_pending_actions/"', local, re.M)
    assert "--item cos_pending_actions" in local                             # sealed: it holds the owner's words
    manual = (REPO / "scripts" / "operations" / "minimoi_1_2_backup.sh").read_text()
    assert re.search(r"^FILES=\(.*\bcos_pending_actions\b", manual, re.M)
