"""Every tracked path stays acceptable to the publisher, so HEAD can be a build base.

Mirrors the per-name rule in core/agent_publisher/git_base.walk_tree (delta_path);
the opt-in real-size test proves the full walk. A name with ':' (the April 2026
German transcript-header bug) made the whole repository unusable as a base.
"""
import subprocess
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def bad_name(name):
    return (name in ('', '.', '..') or name.casefold() == '.git'
            or unicodedata.normalize('NFC', name) != name
            or any(ord(c) < 32 or ord(c) == 127 or c in '\\:' for c in name)
            or len(name.encode()) > 255)


def test_tracked_paths_are_valid_build_base_names():
    raw = subprocess.run(['git', 'ls-files', '-z'], cwd=ROOT, check=True, capture_output=True).stdout
    paths = [p for p in raw.decode('utf-8').split('\0') if p]
    assert paths
    bad = sorted(p for p in paths if any(bad_name(part) for part in p.split('/')))
    assert bad == []
    seen = {}
    clashes = []
    for path in paths:
        parts = path.split('/')
        for depth in range(1, len(parts) + 1):
            key = '/'.join(parts[:depth]).casefold()
            exact = '/'.join(parts[:depth])
            if seen.setdefault(key, exact) != exact:
                clashes.append((seen[key], exact))
    assert clashes == []
