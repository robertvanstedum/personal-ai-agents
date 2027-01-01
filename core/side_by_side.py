"""Independent reads that run at the same time, so a turn waits for the slowest one and not for their sum.

Before a partner answers, the portal reads about ten records in other places (the task service, Chief of Staff's
service, the database, the request ledger). Each takes a tenth of a second to a second, nearly all of it waiting, and
one after another they were most of the time before the answer began (measured on staging, 31 Dec 2026).

For reads only, and only for reads that do not depend on each other. A read keeps its own time limit; nothing here cuts
one short, so what a turn is told does not change.
"""
from __future__ import annotations

import contextvars
import threading


def start(read):
    """Start ``read()`` now, in its own thread. Returns a callable that waits for it and gives its result, or raises what
    it raised; calling it again gives the same. The read sees the caller's context (Flask's ``g`` and the bound request),
    so the caller must collect it before its request ends. Where no thread can be started, the read runs when collected."""
    got = {}
    context = contextvars.copy_context()

    def run():
        try:
            got["value"] = read()
        except BaseException as exc:  # noqa: BLE001 - handed to the caller, who decides what a failed read means
            got["error"] = exc

    thread = threading.Thread(target=context.run, args=(run,), daemon=True, name="side-by-side")
    try:
        thread.start()
    except RuntimeError:
        thread = None

    def result():
        if thread is not None:
            thread.join()
        elif not got:
            run()
        if "error" in got:
            raise got["error"]
        return got["value"]
    return result
