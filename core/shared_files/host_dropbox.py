"""Staging Dropbox enrollment. Off unless MINIMOI_DROPBOX=1.

Token file and registry JSON live on the host. Missing or unverified
inputs fail closed. Polling is not enabled: coverage is incomplete until
R07/R08. CoS and MC grants come from the registry; builders stay absent.
"""
from __future__ import annotations

import os
from pathlib import Path

from .broker import Broker, Context
from .dropbox_live import DropboxLive
from .dropbox_oauth import STORE_ENV, access_token
from .register import load
from .secret_store import SecretRefused

FLAG = "MINIMOI_DROPBOX"
TOKEN_ENV = "MINIMOI_DROPBOX_TOKEN_FILE"
REGISTRY_ENV = "MINIMOI_DROPBOX_REGISTRY"


def enabled(environ=None):
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1"


def _token(environ, *, post=None, now=None):
    if environ.get(STORE_ENV):
        try:
            return access_token(environ, post=post, now=now)
        except SecretRefused as exc:
            raise PermissionError from exc
    raw = environ.get(TOKEN_ENV)
    if not raw:
        raise PermissionError
    path = Path(raw)
    if not path.is_file() or path.stat().st_mode & 0o077:
        raise PermissionError
    token = path.read_text().strip()
    if not token or "\n" in token:
        raise PermissionError
    return token


def registry(environ=None):
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "1":
        raise PermissionError
    raw = env.get(REGISTRY_ENV)
    if not raw:
        raise PermissionError
    path = Path(raw)
    if not path.is_file():
        raise PermissionError
    return load(path)


def broker_from(reg):
    broker = Broker(seed=False, owner=reg["owner"])
    for (actor, space), ops in reg["grants"].items():
        broker.grant(actor, space, set(ops))
    broker.grant("sync-worker", "Planning", {"read"}, purpose="sync")
    broker.grant("sync-worker", "Professional", {"read"}, purpose="sync")
    return broker


def enroll(environ=None, *, transport=None):
    """Verify account, folder ids, app path and sharing. Does not copy files."""
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "1":
        raise PermissionError
    reg = registry(env)
    live = transport or DropboxLive(_token(env, post=None))
    access = {space: live.enroll(folder) for space, folder in reg["approved"].items()}
    for space, folder in reg["approved"].items():
        got = access[space]
        if got.physical_app_path != "Apps/" + folder.app or not got.effective_access:
            raise PermissionError
    return {
        "owner": reg["owner"],
        "app": reg["app"],
        "account": reg["account"],
        "workspaces": sorted(reg["approved"]),
        "folder_ids": {space: folder.folder_id for space, folder in reg["approved"].items()},
        "worker": Context("sync-worker", owner=reg["owner"], purpose="sync").purpose,
    }
