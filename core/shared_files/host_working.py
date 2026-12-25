"""Host switch for the working-files view. Off unless MINIMOI_WORKING_VIEW=1.

Implements the host side of the fast follow after 1.3 (issue 977); build spec specs/working-files-read-977.md.
The host names three things: the private copy (MINIMOI_WORKING_VIEW_ROOT, mounted read-only into the tool service
and into no agent container), the owner's folder register (MINIMOI_DROPBOX_REGISTRY), and optionally how old a
check may be (MINIMOI_WORKING_VIEW_MAX_AGE, seconds; five minutes when unset, as SHARED_WORKING_FILES v0.6 says).
A missing or inconsistent input refuses; nothing here falls back to another source.

DEPARTURE from v0.6, owner-approved 25 December 2026: only the Planning workspace is served, and only for reading.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from .register import load
from .working_view import WorkingView

FLAG = "MINIMOI_WORKING_VIEW"
ROOT_ENV = "MINIMOI_WORKING_VIEW_ROOT"
AGE_ENV = "MINIMOI_WORKING_VIEW_MAX_AGE"
REGISTRY_ENV = "MINIMOI_DROPBOX_REGISTRY"
PRINCIPAL_ENV = "MINIMOI_WORKING_VIEW_PRINCIPAL"   # optional: this service's own name for the register's owner
SERVED = "Planning"
READERS = frozenset({"MC", "CoS"})


def shape(arguments) -> str:
    """Which lookup a call asks for: "working" (find, or open with offset) or "sealed" (planning and view).
    Refuses (ValueError) every other combination, so a half-formed call is told what to send rather than denied."""
    keys = set(arguments) - {"operation"}
    if keys == {"find"} or ("open" in keys and keys <= {"open", "offset"}):
        return "working"
    if keys == {"planning", "view"}:
        return "sealed"
    raise ValueError


def enabled(environ=None):
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1"


class Working:
    """What a lookup needs: the view, and whether this partner may read it for this owner right now."""

    def __init__(self, view, registry_path, principal=None):
        # principal: the name this service's turns carry for the register's owner, where the two differ (a host whose
        # installation principal is the portal's signed id while the register names the member). None: the same name.
        self.view, self._registry, self._principal = view, Path(registry_path), principal

    def allowed(self, actor, principal) -> bool:
        """True only when the register, read now, grants this partner read on the served workspace for this
        owner, and the copy on disk was read from that same owner, account and folder. Anything else is False:
        a withdrawn or unreadable register refuses the next call, including one already in progress.
        Raises Unavailable, for a granted caller only, when there is no verified copy to compare."""
        if actor not in READERS or type(principal) is not str or not principal:
            return False
        try:
            reg = load(self._registry)
        except (OSError, ValueError, PermissionError):
            return False
        folder = reg["approved"].get(SERVED)
        if (folder is None or (self._principal or reg["owner"]) != principal
                or "read" not in reg["grants"].get((actor, SERVED), ())):
            return False
        # Only a caller who holds the grant learns that the copy is missing (Unavailable): "could not check".
        return self.view.binding() == {"owner": reg["owner"], "account": folder.account,
                                       "folder_id": folder.folder_id, "workspace": SERVED, "root": folder.root}


def working(environ=None, *, clock=time.time):
    """The view and its grant check for this host. Refuses (PermissionError) when switched off or misconfigured."""
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "1":
        raise PermissionError
    raw, registry = env.get(ROOT_ENV), env.get(REGISTRY_ENV)
    if not raw or not registry:
        raise PermissionError
    root = Path(raw)
    if not root.is_absolute() or root.resolve() != root or not root.is_dir() or not Path(registry).is_file():
        raise PermissionError
    age = env.get(AGE_ENV)
    try:
        max_age = 300.0 if age in (None, "") else float(age)
    except ValueError:
        raise PermissionError from None
    if not 0 < max_age <= 3600:
        raise PermissionError
    return Working(WorkingView(root, clock=clock, max_age=max_age), registry, env.get(PRINCIPAL_ENV) or None)
