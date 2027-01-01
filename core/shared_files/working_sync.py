"""One pass of the working-files worker: read the store, verify, publish the server's private copy.

Run as `python -m core.shared_files.working_sync` once a minute by scripts/operations/working_files_worker.sh
(issue 977; build spec specs/working-files-read-977.md). It is the only process that holds the store's consent.
It reads Planning first, then the owner's professional folder into its own folder of the same copy. Each has its own index
and status, so one that fails leaves the other as it is. It prints one line for each, with counts and a reason code, never a file name, a path inside the store or a credential.

Off unless MINIMOI_DROPBOX=1. Reads MINIMOI_DROPBOX_REGISTRY and the consent store that host_dropbox.py names,
and writes only under MINIMOI_WORKING_VIEW_ROOT.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .dropbox_live import DropboxLive
from .host_dropbox import _token, registry
from .host_working import PROFESSIONAL, PROFESSIONAL_DIR, ROOT_ENV, SERVED
from .working_replica import sync


FETCH_SECONDS = 25        # the professional folder's first copy is large: it is fetched over several passes, so that
#                           Planning is still read every minute meanwhile


def main(environ=None, *, transport=None) -> int:
    env = os.environ if environ is None else environ
    try:
        reg = registry(env)                       # refuses unless the switch is on and the register is valid
        folder = reg["approved"][SERVED]
        root = env.get(ROOT_ENV)
        if not root:
            raise PermissionError
        live = transport or DropboxLive(_token(env))
        out = sync(live, folder, root, owner=reg["owner"])
    except (PermissionError, KeyError, OSError):
        print("working-files: failed reason=not-configured")
        return 2
    code = _said("working-files", out)
    try:
        own = Path(root) / PROFESSIONAL_DIR
        own.mkdir(mode=0o755, exist_ok=True)
        out = sync(live, reg["approved"][PROFESSIONAL], own, owner=reg["owner"], seconds=FETCH_SECONDS)
    except (PermissionError, KeyError, OSError):
        out = {"reason": "not-configured"}
    return max(code, _said("working-files professional", out))


def _said(name, out):
    if out.get("ok"):
        print(name + ": ok files=%(files)d copied=%(copied)d held=%(held)d not_served=%(excluded)d full=%(full)s" % out)
        return 0
    print("%s: failed reason=%s" % (name, out.get("reason")))
    return 1


if __name__ == "__main__":
    sys.exit(main())
