"""#967: reclaim leftover operator trees after a successful nightly files backup. No AWS, no Docker."""
from __future__ import annotations

import importlib.util
import os
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("reclaim_operator_trees", REPO / "scripts/host/reclaim_operator_trees.py")
reclaim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reclaim)


def _tree(root: Path, name: str, *, age_days: int, keep: bool = False) -> Path:
    p = root / name
    p.mkdir()
    (p / "note.txt").write_text(name)
    if keep:
        (p / ".keep").write_text("keep\n")
    old = time.time() - age_days * 86400
    os.utime(p, (old, old))
    return p


def test_dry_run_lists_old_trees_and_keeps_clean_and_dotkeep(tmp_path):
    root = tmp_path / "operators"
    root.mkdir()
    _tree(root, "mm13-5a244bed", age_days=10)
    _tree(root, "mm13-clean-390f71a7", age_days=10)
    _tree(root, "work-modes-w3-20261111", age_days=10, keep=True)
    _tree(root, "mm13-today", age_days=0)
    found = reclaim.candidates(root, keep_glob="*-clean-*", min_age_days=2)
    names = [p.name for p in found]
    assert names == ["mm13-5a244bed"]
    code = reclaim.reclaim(root, keep_glob="*-clean-*", min_age_days=2, execute=False, reserve_gib=5)
    assert code == 0
    assert (root / "mm13-5a244bed").is_dir()
    assert (root / "mm13-clean-390f71a7").is_dir()
    assert (root / "work-modes-w3-20261111").is_dir()
    assert (root / "mm13-today").is_dir()


def test_execute_deletes_only_listed_leftovers(tmp_path):
    root = tmp_path / "operators"
    root.mkdir()
    _tree(root, "mm13-upload-guard", age_days=8)
    _tree(root, "mm13-clean-390f71a7", age_days=8)
    _tree(root, "planning-write-6701b405", age_days=8, keep=True)
    code = reclaim.reclaim(root, keep_glob="*-clean-*", min_age_days=2, execute=True, reserve_gib=5)
    assert code == 0
    assert not (root / "mm13-upload-guard").exists()
    assert (root / "mm13-clean-390f71a7").is_dir()
    assert (root / "planning-write-6701b405").is_dir()
