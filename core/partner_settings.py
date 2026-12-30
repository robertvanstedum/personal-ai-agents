"""The owner's Voice, named voices, delivery and own default model for one partner, kept by MiniMoi, not by the browser (#659,
#661; specs/model-selector-2026-12-30.md, specs/partner-voices-2026-12-30.md).

One document per owner per partner: ``{"voice": "openai"|"xai", "revision": n, "updated_at": iso}`` and, once he has set a
default model, ``model`` (a route id, or null after he went back), ``model_revision`` and ``model_updated_at``. Once he has
chosen a named voice or a delivery: ``voice_names`` ({"openai": <name>, "xai": <name>}, one per provider), ``delivery``,
``voice_revision`` and ``voice_updated_at``. ``voice`` is the provider; the name is another choice. The three are
separate choices with separate revisions: a write of one keeps the others. A file without ``voice_revision`` means the
voice card's defaults. A file without ``model`` means no default of his own; the default is then derived from the voice
(core.model_routes.picker). A model chosen for one conversation is kept with that conversation, not here. Phone, desktop and car read the same file, and a new conversation starts on it.

File-first: ``<root>/partner-settings/<sha256(owner)>/<partner>.json``, replaced atomically (core.durable_files) under an
exclusive lock on a sibling file, so a read-check-write never loses another device's change. Each container keeps only
its own partner's file (MC in the portal, CoS in the CoS service). ``<partner>-last-call.json`` beside it is evidence, not a
choice: what the last call was started with.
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


class VoiceChoiceConflict(Exception):
    """The page saw an older ``voice_revision``: the named voice or the delivery was changed first elsewhere."""

    def __init__(self, revision: int):
        super().__init__("partner voice choice revision conflict")
        self.revision = revision


KEEP = object()            # set_voice_choice: this part is not being changed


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
        ``model_revision`` are present only once a default model was set, ``voice_names``, ``delivery`` and ``voice_revision``
        only once a named voice or delivery was. All are what was saved, not proof that it can still be used:
        picker.partner_default and core.realtime_voice.partner_voices decide that."""
        return self._read(fsio.read_doc(self._path(owner)) or {})

    @staticmethod
    def _read(doc: dict) -> dict:
        voice = doc.get("voice") if doc.get("voice") in VOICES else None
        out = {"voice": voice, "revision": int(doc.get("revision") or 0), "updated_at": doc.get("updated_at")}
        if "model_revision" in doc:
            model = doc.get("model")
            out.update(model=model if isinstance(model, str) and model else None,
                       model_revision=int(doc.get("model_revision") or 0))
        if "voice_revision" in doc:
            names, delivery = doc.get("voice_names"), doc.get("delivery")
            names = names if isinstance(names, dict) else {}
            out.update(voice_names={p: names[p] for p in VOICES if isinstance(names.get(p), str) and names[p]},
                       delivery=delivery if isinstance(delivery, str) and delivery else None,
                       voice_revision=int(doc.get("voice_revision") or 0))
        return out

    def set_voice(self, owner: str, voice: str, revision: int) -> dict:
        """Saves the Voice (the provider) and keeps every other choice, the name saved for each provider included. A stale
        ``revision`` raises SettingsConflict and writes nothing."""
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
        """Saves the owner's default model for this partner (None: back to the standard default) and keeps the Voice and
        the named voices. A stale ``revision`` raises DefaultModelConflict and writes nothing. The caller has checked the route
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

    def set_voice_choice(self, owner: str, revision: int, *, name=KEEP, delivery=KEEP) -> dict:
        """Saves a named voice (``name``: (provider, name); a None name goes back to the card's), a delivery (None: the
        card's), or both, and keeps the Voice, the other provider's name and the default model. A stale ``revision`` raises
        VoiceChoiceConflict and writes nothing. The caller has checked both (menu.choose_voice_name); this store holds no
        list of voices."""
        with self._locked(owner) as path:
            doc = fsio.read_doc(path) or {}
            current = int(doc.get("voice_revision") or 0)
            if revision != current:
                raise VoiceChoiceConflict(current)
            names = doc.get("voice_names")
            names = dict(names) if isinstance(names, dict) else {}
            if name is not KEEP:
                provider, chosen = name
                if provider not in VOICES:
                    raise ValueError("unknown voice provider")
                names.pop(provider, None)
                if chosen is not None:
                    names[provider] = chosen
            doc = {**doc, "voice_names": names, "delivery": doc.get("delivery") if delivery is KEEP else delivery,
                   "voice_revision": current + 1, "voice_updated_at": _now()}
            fsio.write_doc(path, doc)
        return self._read(doc)

    def _call_path(self, owner: str) -> Path:
        return self._path(owner).with_name(f"{self.partner}-last-call.json")

    def keep_call(self, owner: str, *, provider: str, requested_model, served_model, voice: str, delivery: str) -> None:
        """What the last call was started with (evidence for the menu, no words of the call). It replaces the one before."""
        fsio.write_doc(self._call_path(owner), {"provider": provider, "requested_model": requested_model,
                                               "served_model": served_model, "voice": voice, "delivery": delivery, "at": _now()})

    def last_call(self, owner: str) -> dict | None:
        """The last call started, or None when none is recorded or readable; the menu never fails for it."""
        try:
            return fsio.read_doc(self._call_path(owner))
        except (OSError, ValueError):
            return None
