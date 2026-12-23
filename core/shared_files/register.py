"""Owner Dropbox workspace registry. No credentials, tokens, or live calls.

R06: two roots from Shared Working Files v0.6. Folder registration records
identity and standing CoS/MC grants. Builders stay denied. Registration is
not activation and not a read grant until the live enroll check succeeds.
"""
from __future__ import annotations

import json
from pathlib import Path

from .dropbox_adapter import Folder

PLANNING_ROOT = "MiniMoi/planning-studio"
PROFESSIONAL_ROOT = "MiniMoi/minimoi-private/professional"
ALLOWED_ROOTS = {PLANNING_ROOT: "Planning", PROFESSIONAL_ROOT: "Professional"}
# Physical Dropbox App Folder. Logical MiniMoi roots live inside it.
ALLOWED_APP = "MiniMoi Working Files"
ALLOWED_ACTORS = frozenset({"MC", "CoS"})
ALLOWED_OPS = frozenset({"read", "create", "revise"})
BUILDERS = frozenset({
    "Grok", "Codex", "Claude", "Claude Code", "claude", "codex", "grok",
    "claude-code", "builder",
})


def api_path(folder: Folder) -> str:
    """App-relative path. Physical app folder is not the logical MiniMoi prefix."""
    if folder.app != ALLOWED_APP or folder.root not in ALLOWED_ROOTS:
        raise PermissionError
    return "/" + folder.root


def load(path) -> dict:
    raw = Path(path).read_text()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise PermissionError
    owner = data.get("owner")
    app = data.get("app")
    account = data.get("account")
    spaces = data.get("workspaces")
    if (not isinstance(owner, str) or not owner or app != ALLOWED_APP
            or not isinstance(account, str) or not account.startswith("dbid:")
            or not isinstance(spaces, list) or len(spaces) != 2):
        raise PermissionError
    approved = {}
    grants = {}
    seen_roots = set()
    for item in spaces:
        if not isinstance(item, dict):
            raise PermissionError
        root = item.get("root")
        workspace = item.get("workspace")
        folder_id = item.get("folder_id")
        given = item.get("grants")
        if (root not in ALLOWED_ROOTS or ALLOWED_ROOTS[root] != workspace
                or root in seen_roots or not isinstance(folder_id, str)
                or not folder_id.startswith("id:") or not isinstance(given, dict)):
            raise PermissionError
        seen_roots.add(root)
        for actor, ops in given.items():
            if actor in BUILDERS or actor not in ALLOWED_ACTORS:
                raise PermissionError
            if not isinstance(ops, list) or set(ops) - ALLOWED_OPS or not ops:
                raise PermissionError
            grants[actor, workspace] = frozenset(ops)
        if set(given) != ALLOWED_ACTORS:
            raise PermissionError
        approved[workspace] = Folder(account, app, folder_id, root, workspace)
    if seen_roots != set(ALLOWED_ROOTS):
        raise PermissionError
    return {"owner": owner, "app": app, "account": account, "approved": approved, "grants": grants}
