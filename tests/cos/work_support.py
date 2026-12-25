"""Helpers the Work tests share with their fixtures (tests/cos/conftest.py).

A module of its own, not conftest.py: with several test folders on one command line, "conftest" is whichever
folder pytest loaded last, so importing a name from it fails."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path


class Crash(RuntimeError):
    """A failure injected at one exact step of a transaction."""


def tree_snapshot(root):
    """Every name, mode, size and digest under ``root``, for equality checks."""
    entries = {}
    for directory, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(directory) / name
            relative = str(path.relative_to(root))
            raw = path.read_bytes()
            entries[relative] = (
                os.stat(path).st_mode,
                len(raw),
                hashlib.sha256(raw).hexdigest(),
            )
        for name in sorted(dirnames):
            path = Path(directory) / name
            entries[str(path.relative_to(root)) + "/"] = ("dir",)
    return entries
