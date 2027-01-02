"""Vault admission for assurance discussion chats.

Automatic UAT trial chats stay marked and stay out of the Vault. A title is
not a label. Marked chats stay out of the Vault on every host until a later
server-owned admission label exists. Production test chats stay out of the
Vault, the shared record, and recall.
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
    """True when a marked chat may enter the Vault. Fail closed otherwise.

    A title is not a label. Marked chats stay out until a server-owned label says otherwise.
    """
    if marked in (None, False):
        return True
    return False


def vault_chat_allowed(*, marked, title, instance=None, environment=None) -> bool:
    """Admit unmarked chats. Marked chats stay out, including a title that names a test."""
    if marked in (None, False):
        return True
    staging = instance == STAGING_MC_INSTANCE or environment == STAGING_COS_ENVIRONMENT
    return admit_marked_chat(marked=marked, title=title, staging=staging)
