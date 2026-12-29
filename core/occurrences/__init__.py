"""The record of what happened, read by both partners from their own place.

Implements steps A and 0 of the central information flow (INIT-2026-0038, spec v0.2; build spec
specs/central-information-flow-steps-a-0.md). This is the mediation layer only: it captures what a source says
happened, keeps the original whole, and hands it on. It decides nothing about what a thing means.

Off unless MINIMOI_OCCURRENCES=1 and the host has a database. Off means every caller gets nothing and no
partner's turn changes.
"""
from __future__ import annotations

import os

FLAG = "MINIMOI_OCCURRENCES"
READERS = ("mc", "cos")


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1" and bool(os.environ.get("DATABASE_URL"))


def record():
    """This host's record. One short connection per call, as the supervision store does. Not named ``store``: that is
    this package's module, and importing it would replace a function of the same name after its first call."""
    import psycopg2

    from .store import Occurrences
    dsn = os.environ["DATABASE_URL"]
    return Occurrences(lambda: psycopg2.connect(dsn, connect_timeout=5, options="-c statement_timeout=8000"))
