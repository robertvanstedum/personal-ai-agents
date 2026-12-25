"""Validate the pinned host files without modifying a checkout or its index."""
import hashlib
import json
from pathlib import Path
import sys

if len(sys.argv)!=3 or sys.argv[2] not in {"before","after"}:
    raise SystemExit("usage: python check_files.py CHECKOUT before|after")
root = Path(sys.argv[1]).resolve()
manifest = json.loads(Path(__file__).with_name("PREIMAGES.json").read_text())
for name, expected in manifest["files"].items():
    path = root / name
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise SystemExit(f"unexpected path {name}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
    if digest != expected[sys.argv[2]]:
        raise SystemExit(f"changed file {name}")
print("PASS", sys.argv[2], len(manifest["files"]), "verified host paths")
