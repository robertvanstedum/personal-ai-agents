"""C19: this adapter does not import or change the consumer Grok importer."""
from __future__ import annotations

import ast
from pathlib import Path

from core.memory_shelf.inbox import GROK_BACKEND, is_grok_zip

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "core" / "grok_build_capture"


def test_grok_chat_importer_module_still_imports():
    assert GROK_BACKEND == "prod-grok-backend.json"
    assert callable(is_grok_zip)


def test_adapter_does_not_import_grok_chat_importer():
    forbidden = {"core.memory_shelf.inbox", "core.memory_shelf"}
    for path in PKG.rglob("*.py"):
        tree = ast.parse(path.read_text("utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name not in forbidden
                assert not name.startswith("core.memory_shelf")
