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
    return producers.start(environ, threads=threads, owner=work_threads.OWNER, task_client=_tasks(environ))


def _tasks(environ):
    """The task service with the credential this portal already holds for Master Craftsman's seat, or None where it has none."""
    import os
    env = os.environ if environ is None else environ
    url, token = (str(env.get(k) or "").strip() for k in ("PARTNERSHIP_TASKS_URL", "PARTNERSHIP_MC_TOKEN_FILE"))
    if not (url and token):
        return None
    from services.partnership_tasks.client import TaskClient, read_token
    return TaskClient(url, lambda: read_token(token), timeout=(3, 10))
