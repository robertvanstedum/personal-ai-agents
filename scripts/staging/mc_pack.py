#!/usr/bin/env python3
"""Switch Master Craftsman on staging between the current persona and an experiment pack, and back.

  python3 scripts/staging/mc_pack.py status
  python3 scripts/staging/mc_pack.py light            # the pruned persona and its three skills
  python3 scripts/staging/mc_pack.py current          # back as before: both overlays removed, then checked
  python3 scripts/staging/mc_pack.py current --force  # back even if something else changed since the switch
  python3 scripts/staging/mc_pack.py light --dry-run  # every check, nothing recreated

A switch recreates Master Craftsman's container, so it is down for a few minutes, and the portal's, to turn the pack's
cards on (and "current" off again). Staging only: the one door used is the staging
host's SSM runner. Nothing here builds an image, makes a persona release or touches production.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PACKS = REPO / "services/mc_operations/packs"
HOST_PROGRAM = Path(__file__).with_name("mc_pack_host.py")
SSM_RUN = Path("~/minimoi-runtime/operators/dev-to-aws-staging-20261030/ssm_run.sh").expanduser()
PORTAL_FILES = ("core/mc_tools/cards.py",)
PORTAL_BASE_REF = "origin/main"
SSM_TIMEOUT_S = "4500"  # more than the host's own waits added up, reverts included, so SSM never cuts a switch short


def pack_files(pack: str) -> dict[str, bytes]:
    """{path in the payload: bytes}: the persona folder MC's start script verifies, and what the portal serves."""
    folder = PACKS / pack
    manifest = json.loads((folder / "manifest.json").read_text())
    names = ["manifest.json", *manifest["files"]]
    files = {}
    for name in names:
        raw = (folder / name).read_bytes()
        if name in manifest["files"] and hashlib.sha256(raw).hexdigest() != manifest["files"][name]:
            raise SystemExit(f"refused: {pack}/{name} does not match the pack's manifest")
        files[f"persona/{name}"] = raw
        if name == "manifest.json" or name.startswith("skills/"):
            files[f"portal/packs/{pack}/{name}"] = raw
    for name in PORTAL_FILES:
        files[f"portal/{name}"] = (REPO / name).read_bytes()
    return files


def pack_payload(files: dict[str, bytes]) -> str:
    """The same files give the same payload, so the host's folder name follows the content."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for name in sorted(files):
            entry = tarfile.TarInfo(name)
            entry.size = len(files[name])
            tar.addfile(entry, io.BytesIO(files[name]))
    import gzip
    return base64.b64encode(gzip.compress(buffer.getvalue(), mtime=0)).decode()


def base_hashes() -> dict[str, str]:
    """The portal files this change was written against."""
    out = {}
    for name in PORTAL_FILES:
        shown = subprocess.run(["git", "-C", str(REPO), "show", f"{PORTAL_BASE_REF}:{name}"], capture_output=True,
                               check=True)
        out[name] = hashlib.sha256(shown.stdout).hexdigest()
    return out


def host_script(request: dict) -> str:
    packed = base64.b64encode(json.dumps(request).encode()).decode()
    return f"export MC_PACK_REQUEST={packed}\npython3 -I - <<'MCPACK'\n{HOST_PROGRAM.read_text()}\nMCPACK\n"


def request_for(action: str, dry_run: bool, force: bool = False) -> dict:
    if action in ("status", "current"):
        return {"op": action, "dry_run": dry_run, "force": force}
    return {"op": "pack", "pack": action, "dry_run": dry_run, "payload": pack_payload(pack_files(action)),
            "base_hashes": base_hashes()}


def main(argv=None) -> int:
    packs = sorted(p.parent.name for p in PACKS.glob("*/manifest.json"))
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=["status", "current", *packs])
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="with current: recreate even if other things changed")
    args = parser.parse_args(argv)
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as handle:
        handle.write(host_script(request_for(args.action, args.dry_run, args.force)))
        handle.flush()
        done = subprocess.run([str(SSM_RUN), handle.name, SSM_TIMEOUT_S], env={**os.environ, "RAW_PUBLIC_OUTPUT": "1"},
                              capture_output=True, text=True)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return 0 if "[status: Success]" in done.stdout else 1


if __name__ == "__main__":
    raise SystemExit(main())
