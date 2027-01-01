"""Host switch for the working-files view. Off unless MINIMOI_WORKING_VIEW=1.

Implements the host side of the fast follow after 1.3 (issue 977); build spec specs/working-files-read-977.md.
The host names three things: the private copy (MINIMOI_WORKING_VIEW_ROOT, mounted read-only into the tool service
and into no agent container), the owner's folder register (MINIMOI_DROPBOX_REGISTRY), and optionally how old a
check may be (MINIMOI_WORKING_VIEW_MAX_AGE, seconds; five minutes when unset, as SHARED_WORKING_FILES v0.6 says).
A missing or inconsistent input refuses; nothing here falls back to another source.

DEPARTURE from v0.6, owner-approved 25 December 2026: only for reading. The Planning workspace is served, and since
1 January 2027 (the owner's decision, issue 1072) the Professional workspace beside it, from its own copy in the
folder "professional" of the same root, so no host needs a new mount.
"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from .register import load
from .working_view import NotCurrent, Unavailable, WorkingView, _SearchText

FLAG = "MINIMOI_WORKING_VIEW"
ROOT_ENV = "MINIMOI_WORKING_VIEW_ROOT"
AGE_ENV = "MINIMOI_WORKING_VIEW_MAX_AGE"
REGISTRY_ENV = "MINIMOI_DROPBOX_REGISTRY"
PRINCIPAL_ENV = "MINIMOI_WORKING_VIEW_PRINCIPAL"   # optional: this service's own name for the register's owner
SERVED = "Planning"
PROFESSIONAL, PROFESSIONAL_DIR = "Professional", "professional"
READERS = frozenset({"MC", "CoS"})


_PROFESSIONAL_TEXT = _SearchText(24 * 1024 * 1024)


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
    """What a lookup needs: the view, and whether this partner may read it for this owner right now.

    ``view`` is Planning, and every reader that takes it alone (meetings, the record) sees Planning alone. The
    professional copy is reached only through find() and open() here, which the private owner lookup uses.
    """

    def __init__(self, view, registry_path, principal=None, professional=None):
        self.professional = professional
        # principal: the name this service's turns carry for the register's owner, where the two differ (a host whose
        # installation principal is the portal's signed id while the register names the member). None: the same name.
        self.view, self._registry, self._principal = view, Path(registry_path), principal

    def allowed(self, actor, principal) -> bool:
        """True only when the register, read now, grants this partner read on the served workspace for this
        owner, and the copy on disk was read from that same owner, account and folder. Anything else is False:
        a withdrawn or unreadable register refuses the next call, including one already in progress.
        Raises Unavailable, for a granted caller only, when there is no verified copy to compare."""
        return self._granted(actor, principal, SERVED, self.view)

    def extra(self, actor, principal) -> str:
        """The professional copy for a caller who already holds allowed(): "yes", "no" (no grant, or none kept here),
        or "unknown" when the grant holds and there is no verified copy to read."""
        if self.professional is None:
            return "no"
        try:
            return "yes" if self._granted(actor, principal, PROFESSIONAL, self.professional) else "no"
        except Unavailable:
            return "unknown"

    def find(self, query, extra="no") -> dict:
        """One answer over what this caller may read. Both workspaces keep room in it, so a word that fills the one
        does not hide the other; each hit names its workspace, and a professional path begins with "Professional/"."""
        found = self.view.find(query)
        for hit in found["hits"]:
            hit["workspace"] = SERVED
        if extra == "no":
            return found
        if extra == "unknown":
            return {**found, "scope": found["scope"] + NOT_CHECKED}
        try:
            other = self.professional.find(query)
        except Unavailable:
            return {**found, "scope": found["scope"] + NOT_CHECKED}
        mine = [_labelled(hit) for hit in other["hits"]]
        half = LIMIT // 2
        theirs = found["hits"][:max(half, LIMIT - len(mine))]
        mine = mine[:max(half, LIMIT - len(theirs))]
        hits = sorted(theirs + mine, key=lambda h: h["modified"] or "", reverse=True)
        hits.sort(key=lambda h: h["matched"] != "name")
        total = found["total"] + other["total"]
        return {"hits": hits, "total": total, "truncated": total > len(hits), "unread": found["unread"] + other["unread"],
                "scope": found["scope"] + " " + other["scope"],
                "freshness": {**found["freshness"], "professional": _fresh(other)}}

    def open(self, reference, offset=0, extra="no") -> dict:
        """One current revision from the workspace that holds it. Refuses as the view does."""
        if extra != "yes" or type(reference) is not str:
            try:
                return dict(self.view.open(reference, offset), workspace=SERVED)
            except NotCurrent:
                if extra == "unknown" and type(reference) is str and reference.strip().casefold().startswith(PREFIX.casefold()):
                    # "could not check", never "no such file"
                    raise Unavailable from None
                raise
        wanted = reference.strip()
        bare = wanted.lstrip("/")
        inside = bare.casefold().startswith(PREFIX.casefold())
        def planning():
            return dict(self.view.open(wanted, offset), workspace=SERVED)
        def professional():
            out = self.professional.open(bare[len(PREFIX):] if inside else wanted, offset)
            return {**_labelled(out), "freshness": {"professional": _fresh(out)}}
        first, second = (professional, planning) if inside else (planning, professional)
        try:
            return first()
        except NotCurrent:
            return second()

    def _granted(self, actor, principal, workspace, view):
        if actor not in READERS or type(principal) is not str or not principal:
            return False
        try:
            reg = load(self._registry)
        except (OSError, ValueError, PermissionError):
            return False
        folder = reg["approved"].get(workspace)
        if (folder is None or (self._principal or reg["owner"]) != principal
                or "read" not in reg["grants"].get((actor, workspace), ())):
            return False
        # Only a caller who holds the grant learns that the copy is missing (Unavailable): "could not check".
        return view.binding() == {"owner": reg["owner"], "account": folder.account,
                                  "folder_id": folder.folder_id, "workspace": workspace, "root": folder.root}


LIMIT, PREFIX = 20, PROFESSIONAL + "/"
NOT_CHECKED = " I could not check the owner's professional folder: no verified copy is here. Do not say a file is not there."


def _labelled(row):
    """A professional row as the partners see it. Its path opens as written, and no Planning path can be taken for it."""
    out = {**row, "workspace": PROFESSIONAL, "path": PREFIX + row["path"]}
    if "folder" in row:
        out["folder"] = PROFESSIONAL if row["folder"] == "." else PREFIX + row["folder"]
    return out


def _fresh(answer):
    working = dict(answer["freshness"]["working"])
    return {**working, "say": "Professional folder. " + working["say"]}


def read_ahead(environ=None, delay=15.0):
    """At the start of a service: read both folders' text in the background, so the first search is complete too.
    Returns the thread, or None where the working files are switched off. Never raises and never blocks."""
    if not enabled(environ):
        return None

    def run():
        time.sleep(delay)               # the service's own start comes first
        try:
            here = working(environ)
        except PermissionError:
            return
        for view in (here.professional, here.view):
            if view is not None:
                try:
                    view.read_ahead()
                except Unavailable:     # no copy yet: the first search will say so
                    pass
    thread = threading.Thread(target=run, name="working-files-start", daemon=True)
    thread.start()
    return thread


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
    own = root / PROFESSIONAL_DIR        # a link there would lead out of the mounted copy: not served
    professional = WorkingView(own, clock=clock, max_age=max_age, searched=_PROFESSIONAL_TEXT) if own.resolve() == own else None
    return Working(WorkingView(root, clock=clock, max_age=max_age), registry, env.get(PRINCIPAL_ENV) or None, professional)
