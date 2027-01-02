"""Which hosts may switch Service Assurance on.

Staging stays on the marked dev host. Production may switch on only with the
matching production role and https://minimoi.ai. Mixed or missing flags stay off.
The staging UAT sign-in door is not part of this check and stays closed on
production.
"""
from __future__ import annotations

import os

STAGING_BASE = "https://dev.minimoi.ai"
PRODUCTION_BASE = "https://minimoi.ai"
PRODUCTION_ENVS = frozenset({"prod", "production"})


def host_kind(environ=None):
    """Return 'staging', 'production', or None when the command surface stays off."""
    envmap = os.environ if environ is None else environ
    if envmap.get("MINIMOI_ASSURANCE") != "1":
        return None
    env = envmap.get("MINIMOI_ENV")
    role = envmap.get("MINIMOI_ROLE")
    base = envmap.get("BASE_URL")
    if env == "staging" and role == "standby" and base == STAGING_BASE:
        return "staging"
    if env in PRODUCTION_ENVS and role == "production" and base == PRODUCTION_BASE:
        return "production"
    return None


def command_surface_on(environ=None) -> bool:
    return host_kind(environ) is not None


def cos_environment_allowed(environment, environ=None) -> bool:
    kind = host_kind(environ)
    if kind == "staging":
        return environment == "dev"
    if kind == "production":
        return environment == "prod"
    return False
