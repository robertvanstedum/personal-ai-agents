"""Inspect-clone policy for MiniMoi staging containers.

The next overlay must keep portal DNS names, the relay-facing network, and
the Records network Guildhall meetings use, and the task service's network. MC stays on minimoi-mc-internal
only. This module does not talk to Docker.
"""
from __future__ import annotations

PORTAL = "minimoi-portal"
MC = "minimoi-mc-agent"
PORTAL_ALIASES = ("portal", "minimoi-portal")
PORTAL_RELAY_NET = "minimoi-mc-portal"
PORTAL_RECORDS_NET = "minimoi-staging-records"
# The task service lives here only. Without it the portal cannot confirm a Guildhall approval (staging, 23 December 2026).
PORTAL_TASKS_NET = "minimoi-staging-partnership"
MC_INTERNAL = "minimoi-mc-internal"


def _networks(inspect):
    return ((inspect.get("NetworkSettings") or {}).get("Networks")) or {}


def primary_network(inspect):
    host = inspect.get("HostConfig") or {}
    nets = _networks(inspect)
    mode = host.get("NetworkMode") or ""
    if mode in nets:
        return mode
    if mode in ("default", "bridge", "", None) and nets:
        return next(iter(nets))
    return mode or next(iter(nets), "bridge")


def aliases(name, inspect):
    """Compose aliases plus the portal DNS names. Drop 12-char container ids."""
    nets = _networks(inspect)
    primary = nets.get(primary_network(inspect)) or {}
    found = [a for a in (primary.get("Aliases") or []) if a and a != name and len(a) != 12]
    extra = PORTAL_ALIASES if name == PORTAL else ()
    for alias in extra:
        if alias not in found:
            found.append(alias)
    return found


def extra_networks(name, inspect):
    """Networks to attach after docker run --network primary. Never MC-internal on the portal."""
    primary = primary_network(inspect)
    extra = [n for n in _networks(inspect) if n != primary and n != "host"]
    if name == PORTAL:
        for net in (PORTAL_RELAY_NET, PORTAL_RECORDS_NET, PORTAL_TASKS_NET):
            if net not in extra and net != primary:
                extra.append(net)
        extra = [n for n in extra if n != MC_INTERNAL]
    if name == MC:
        extra = [n for n in extra if n == MC_INTERNAL]
    return extra


def network_aliases(name, inspect):
    """Names to give the container on its extra networks: {network: [aliases]}.

    The Guildhall worker for Master Craftsman sits on the relay-facing network and calls the portal by its short
    name. Without the alias there, the name does not resolve and its meetings fail (staging, 23 December 2026)."""
    if name != PORTAL:
        return {}
    return {PORTAL_RELAY_NET: ["portal"]} if PORTAL_RELAY_NET in extra_networks(name, inspect) else {}


def require_mc_internal(inspect):
    net = primary_network(inspect)
    if net != MC_INTERNAL:
        raise RuntimeError("mc network must be minimoi-mc-internal, got " + str(net))
    return net


def policy(name, inspect):
    if name == MC:
        require_mc_internal(inspect)
    return {
        "primary": primary_network(inspect),
        "aliases": aliases(name, inspect),
        "extra_networks": extra_networks(name, inspect),
        "network_aliases": network_aliases(name, inspect),
    }
