#!/usr/bin/env python3
"""Pack the Assurance worker source that the production overlay builds.

The default production install stays off until the overlay file is on the host.
This bundle is the revision-matched tree that deploy_scoped_release.sh builds.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEMBERS = (
    "docker/Dockerfile.assurance",
    "services/__init__.py",
    "services/assurance",
    "tests/assurance/fixtures",
    "core/__init__.py",
    "core/durable_files.py",
    "core/assurance_host.py",
)


def add_path(archive: tarfile.TarFile, relative: str) -> None:
    path = ROOT / relative
    if not path.exists():
        raise SystemExit(f"missing assurance source: {relative}")
    archive.add(path, arcname=relative, recursive=True)


def build(commit: str) -> bytes:
    if len(commit) != 40 or any(ch not in "0123456789abcdef" for ch in commit):
        raise SystemExit("commit must be 40 lowercase hex characters")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for relative in MEMBERS:
            add_path(archive, relative)
        payload = (commit + "\n").encode("ascii")
        info = tarfile.TarInfo("assurance-source.commit")
        info.size = len(payload)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    blob = build(args.commit)
    Path(args.out).write_bytes(blob)
    print(hashlib.sha256(blob).hexdigest())


if __name__ == "__main__":
    main()
