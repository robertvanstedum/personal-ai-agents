"""Where each partner's files live. The two folders are not one list.

Master Craftsman: the guild data root that already holds his send cards, in
``pending-actions/`` beside them. Chief of Staff: beside her voice store, outside
her runtime's mounts. Her runtime does not read this folder.
"""
from __future__ import annotations

import os
from pathlib import Path

from .store import Store


def for_root(root, partner: str) -> Store:
    return Store(root, partner=partner)


def mc_store(guild_root):
    if not guild_root:
        return None
    return Store(Path(guild_root) / "pending-actions", partner="mc")


def cos_store(voice_dir=None):
    folder = voice_dir if voice_dir is not None else os.environ.get("COS_VOICE_DIR")
    if not folder:
        return None
    return Store(Path(folder).parent / "pending-actions", partner="cos")
