"""Vault admission for assurance discussion chats.

Automatic UAT trial chats stay marked and stay out of the Vault. A marked chat
is an assurance discussion only when its title carries SA39-LIVE or SA39-D1.
Staging may admit those marked discussions. Production keeps the UAT door
closed, so production trial chats are ordinary unmarked chats and already
export. A marked chat on production still stays out.
"""
from __future__ import annotations

MARKERS = ("SA39-LIVE", "SA39-D1")
STAGING_MC_INSTANCE = "dev"
STAGING_COS_ENVIRONMENT = "dev"
PRODUCTION_MC_INSTANCE = "production"
PRODUCTION_COS_ENVIRONMENT = "prod"


def is_assurance_discussion(title) -> bool:
    text = str(title or "")
    return any(marker in text for marker in MARKERS)


def admit_marked_chat(*, marked, title, staging: bool) -> bool:
    """True when a marked chat may enter the Vault. Fail closed otherwise."""
    if marked in (None, False):
        return True
    return bool(staging and marked is True and is_assurance_discussion(title))


def vault_chat_allowed(*, marked, title, instance=None, environment=None) -> bool:
    """Admit unmarked chats, and marked staging discussions. Production marked chats stay out."""
    if marked in (None, False):
        return True
    staging = instance == STAGING_MC_INSTANCE or environment == STAGING_COS_ENVIRONMENT
    return admit_marked_chat(marked=marked, title=title, staging=staging)
