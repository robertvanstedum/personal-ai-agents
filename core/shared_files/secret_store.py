"""Isolated secret files. Values never go to logs, chat, or AWS from this adapter."""
from __future__ import annotations

import json
import os
from pathlib import Path


class SecretRefused(PermissionError):
    """Missing, world-readable, or malformed secret material."""


class FileSecretStore:
    """One JSON object at a 0600 path. Group or other bits refuse."""

    def __init__(self, path):
        self.path = Path(path)
        if not self.path.is_absolute():
            raise SecretRefused("absolute secret path required")

    def read(self) -> dict:
        if not self.path.is_file():
            raise SecretRefused("secret missing")
        if self.path.stat().st_mode & 0o077:
            raise SecretRefused("secret is readable by others")
        try:
            data = json.loads(self.path.read_text())
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecretRefused("secret unreadable") from exc
        if not isinstance(data, dict):
            raise SecretRefused("secret unreadable")
        return data

    def write(self, data: dict) -> None:
        if not isinstance(data, dict):
            raise SecretRefused("secret unreadable")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(data, separators=(",", ":")))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)
        os.chmod(self.path, 0o600)


class MemorySecretStore:
    """Tests only. Same refusals, no disk."""

    def __init__(self):
        self._data = None

    def read(self) -> dict:
        if self._data is None:
            raise SecretRefused("secret missing")
        return dict(self._data)

    def write(self, data: dict) -> None:
        if not isinstance(data, dict):
            raise SecretRefused("secret unreadable")
        self._data = dict(data)
