"""The owner's Voice, and his own default model, for one partner, kept by MiniMoi, not by the browser (#659, #661;
specs/model-selector-2026-12-30.md).

One document per owner per partner: ``{"voice": "openai"|"xai", "revision": n, "updated_at": iso}`` and, once he has set a
default model, ``model`` (a route id, or null after he went back), ``model_revision`` and ``model_updated_at``. The two are
separate choices with separate revisions: a write of one keeps the other. A file without ``model`` means no default of
his own; the default is then derived from the voice (core.model_routes.picker). A model chosen for one conversation is kept
with that conversation, not here. Phone, desktop and car read the same file, and a new conversation starts on it.

File-first: ``<root>/partner-settings/<sha256(owner)>/<partner>.json``, replaced atomically (core.durable_files) under an
exclusive lock on a sibling file, so a read-check-write never loses another device's change. Each container keeps only
its own partner's file (MC in the portal, CoS in the CoS service).
"""
from __future__ import annotations

import fcntl
import hashlib
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from core import durable_files as fsio

ROOT_ENV = "MINIMOI_PARTNER_SETTINGS_DIR"
PARTNERS = ("mc", "cos")
VOICES = ("openai", "xai")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class SettingsConflict(Exception):
    """The page saw an older revision: another device changed the choice first."""

    def __init__(self, revision: int):
        super().__init__("partner settings revision conflict")
        self.revision = revision


class DefaultModelConflict(Exception):
    """The page saw an older ``model_revision``: the default model was changed first elsewhere. Not a SettingsConflict,
    so a host can never answer it with the voice's words."""

    def __init__(self, revision: int):
        super().__init__("partner default model revision conflict")
        self.revision = revision


def root_for(default: Path | str | None) -> Path | None:
    """The host's root: the env var when set, else the host's own durable data folder; None where it has neither."""
    value = os.environ.get(ROOT_ENV) or default
    return Path(value) if value else None


class PartnerSettings:
    def __init__(self, root: Path | str, partner: str):
        if partner not in PARTNERS:
            raise ValueError(f"unknown partner {partner!r}")
        self.root, self.partner = Path(root) / "partner-settings", partner

    def _path(self, owner: str) -> Path:
        return self.root / hashlib.sha256(str(owner).encode("utf-8")).hexdigest() / f"{self.partner}.json"

    @contextmanager
    def _locked(self, owner: str):
        path = self._path(owner)
        fsio.ensure_dir(path.parent)
        fd = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield path
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def get(self, owner: str) -> dict:
        """The saved choices, or ``{"voice": None, "revision": 0}`` when the owner never chose here. ``model`` and
        ``model_revision`` are present only once a default model was set. The model is what was saved, not proof that it
        can still be used: picker.partner_default decides that against the host's list."""
        return self._read(fsio.read_doc(self._path(owner)) or {})

    @staticmethod
    def _read(doc: dict) -> dict:
        voice = doc.get("voice") if doc.get("voice") in VOICES else None
        out = {"voice": voice, "revision": int(doc.get("revision") or 0), "updated_at": doc.get("updated_at")}
        if "model_revision" in doc:
            model = doc.get("model")
            out.update(model=model if isinstance(model, str) and model else None,
                       model_revision=int(doc.get("model_revision") or 0))
        return out

    def set_voice(self, owner: str, voice: str, revision: int) -> dict:
        """Saves the Voice and keeps the default model. A stale ``revision`` raises SettingsConflict and writes nothing."""
        if voice not in VOICES:
            raise ValueError("unknown voice")
        with self._locked(owner) as path:
            doc = fsio.read_doc(path) or {}
            current = int(doc.get("revision") or 0)
            if revision != current:
                raise SettingsConflict(current)
            doc = {**doc, "voice": voice, "revision": current + 1, "updated_at": _now()}
            fsio.write_doc(path, doc)
        return self._read(doc)

    def set_model(self, owner: str, route_id: str | None, revision: int) -> dict:
        """Saves the owner's default model for this partner (None: back to the standard default) and keeps the Voice. A
        stale ``revision`` raises DefaultModelConflict and writes nothing. The caller has checked the route
        (menu.choose_default); this store holds no list of models."""
        if route_id is not None and (not isinstance(route_id, str) or not route_id):
            raise ValueError("a default model is a route id or None")
        with self._locked(owner) as path:
            doc = fsio.read_doc(path) or {}
            current = int(doc.get("model_revision") or 0)
            if revision != current:
                raise DefaultModelConflict(current)
            doc = {**doc, "model": route_id, "model_revision": current + 1, "model_updated_at": _now()}
            fsio.write_doc(path, doc)
        return self._read(doc)
