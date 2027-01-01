"""Staging Vault admission for assurance discussion chats.

Automatic UAT trial chats stay marked and stay out of the Vault. A marked chat
is an assurance discussion only when its title carries SA39-LIVE or SA39-D1.
Production instances never admit a marked chat.
"""
from __future__ import annotations

MARKERS = ("SA39-LIVE", "SA39-D1")
STAGING_MC_INSTANCE = "dev"
STAGING_COS_ENVIRONMENT = "dev"


def is_assurance_discussion(title) -> bool:
    text = str(title or "")
    return any(marker in text for marker in MARKERS)


def admit_marked_chat(*, marked, title, staging: bool) -> bool:
    """True when a marked chat may enter the staging Vault. Fail closed otherwise."""
    if marked in (None, False):
        return True
    return bool(staging and marked is True and is_assurance_discussion(title))
