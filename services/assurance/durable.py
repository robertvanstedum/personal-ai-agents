"""Durable writes: prefer core.durable_files, matching existing MiniMoi records."""

import json
from pathlib import Path

from . import state as store


def write_doc(path, record):
    path = Path(path)
    try:
        from core.durable_files import write_doc as _write

        _write(path, record)
        return
    except ImportError:
        store.atomic_write_json(path, record)


def read_doc(path):
    path = Path(path)
    try:
        from core.durable_files import read_doc as _read

        return _read(path)
    except ImportError:
        if not path.is_file():
            return None
        with open(path, encoding="utf-8") as handle:
            doc = json.load(handle)
        return doc if isinstance(doc, dict) else None
