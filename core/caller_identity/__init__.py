"""Who wrote an item that reaches the record (INIT-2026-0038, Pillar 2 cube, Phase 1 slice 1).

The Mac's sync is one authenticated caller that carries items written by several sessions: Codex, Claude Code, Grok
Build, and notes dropped in from vendor chats. Its own token says who delivered. It says nothing about who wrote each
item: until now the author of a note or a ledger event was whatever the item said.

Here each writing session seals what it writes with its own Ed25519 key, at the time it writes it. A host holds public
keys only, so no host can forge a seal and the same seal checks on staging and on production. ``check`` answers
one of four things about an item, and the record keeps that answer beside the author the item claims:

    verified   sealed by the caller the item names as its author
    relayed    sealed by a caller that is not the named author: it vouches that it delivered the item, no more
    claimed    not sealed: the author is only what the item says
    refused    sealed wrongly, or by a caller that may not write this source, or unsealed where a seal is required

Stated limit: sessions that run under one account on one workstation can read each other's keys. Separate keys there
give attribution, not isolation.

``items`` turns a stored note into the item that is sealed, the same way at the writer and at the host. ``keys`` finds a
writer's private key and the host's public ones. Contracts: planning document CONTRACTS_P2_CUBE, section 2.
"""
from .seals import (CLAIMED, REFUSED, RELAYED, VERIFIED, Registry, RegistryError, Verdict, check, generate, seal,
                   statement)

__all__ = ["CLAIMED", "REFUSED", "RELAYED", "VERIFIED", "Registry", "RegistryError", "Verdict", "check", "generate",
           "seal", "statement"]
