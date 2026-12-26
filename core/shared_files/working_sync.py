"""One pass of the working-files worker: read the store, verify, publish the server's private copy.

Run as `python -m core.shared_files.working_sync` once a minute by scripts/operations/working_files_worker.sh
(issue 977; build spec specs/working-files-read-977.md). It is the only process that holds the store's consent.
It prints one line with counts and a reason code, never a file name, a path inside the store or a credential.

Off unless MINIMOI_DROPBOX=1. Reads MINIMOI_DROPBOX_REGISTRY and the consent store that host_dropbox.py names,
and writes only under MINIMOI_WORKING_VIEW_ROOT.
"""
from __future__ import annotations

import os
import sys

from .dropbox_live import DropboxLive
from .host_dropbox import _token, registry
from .host_working import ROOT_ENV, SERVED
from .working_replica import sync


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
    if out.get("ok"):
        print("working-files: ok files=%(files)d copied=%(copied)d held=%(held)d not_served=%(excluded)d full=%(full)s" % out)
        return 0
    print("working-files: failed reason=%s" % out.get("reason"))
    return 1


if __name__ == "__main__":
    sys.exit(main())
