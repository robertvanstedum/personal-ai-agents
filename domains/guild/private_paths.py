"""Where private Guild files live. This repository is public, so none of them is tracked.

Each file is read from production state, or from an untracked folder (data/guild/private/)
in a local checkout. See docs/runbooks/private_guild_files.md.
"""
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PRIVATE_DIR = REPO_ROOT / "data/guild/private"
CONTEXT_TEMPLATE = REPO_ROOT / "domains/guild/config/cos_context.json"


def cos_context_path() -> Path:
    """The live CoS context file, else the neutral template tracked in git.

    Order: GUILD_COS_CONTEXT_PATH; the file beside the live Build Queue (the portal's
    mounted Guild folder); data/guild/private/; the tracked path (the CoS containers
    mount the live file over it).
    """
    explicit = os.environ.get("GUILD_COS_CONTEXT_PATH")
    if explicit:
        return Path(explicit)
    candidates = []
    queue = os.environ.get("GUILD_QUEUE_PATH")
    if queue:
        candidates.append(Path(queue).parent / "cos_context.json")
    candidates.append(PRIVATE_DIR / "cos_context.json")
    for path in candidates:
        if path.is_file():
            return path
    return CONTEXT_TEMPLATE


def cos_context_write_path() -> Path:
    """Where an edit is saved. Never the tracked template, unless it is the mounted live file."""
    path = cos_context_path()
    if path != CONTEXT_TEMPLATE:
        return path
    queue = os.environ.get("GUILD_QUEUE_PATH")
    return (Path(queue).parent if queue else PRIVATE_DIR) / "cos_context.json"


def network_companies_path() -> Path:
    return PRIVATE_DIR / "network_companies.json"


def career_opportunities_path() -> Path:
    return PRIVATE_DIR / "career_opportunities.json"
