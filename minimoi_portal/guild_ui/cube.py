"""The portal's side of the cube (INIT-2026-0038, Phase 1). The portal holds the host's files and the work threads, so
what the server records by itself is brought in from here."""
from __future__ import annotations


def start(environ=None):
    """From the portal's main() only: the timer of core/cube, and the producers. Each has its own switch."""
    from core.cube import passes
    return passes.start(environ), _producers(environ)


def _producers(environ):
    """The guard's results join only where work threads are configured."""
    from core.occurrences import producers
    if not producers.enabled(environ):
        return None
    from . import work_threads
    threads = work_threads.client if work_threads.enabled() else None
    return producers.start(environ, threads=threads, owner=work_threads.OWNER)
