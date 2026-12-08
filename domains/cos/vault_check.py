"""One real Vault search, made as Chief of Staff makes it (#863): from cos-scheduler, with its own settings, network and time limit.

    docker exec minimoi-cos-scheduler python -m domains.cos.vault_check

The Vault's own health check and the weekly checks run inside the Vault's containers, so they stay green when Chief of Staff
gives up on a slow answer. The query is fixed and marked private: the Vault logs neither its words nor what it found. Only
the result, its code and the seconds are printed. Exit 0: an answer came, or the Vault is off here. Exit 1: it failed.
"""
from __future__ import annotations

import sys
import time

from domains.cos import vault_context

QUERY = "what did we decide about the release check"


def check(retrieve=None, clock=time.monotonic) -> tuple[bool, str]:
    started = clock()
    result = vault_context.ask(QUERY, private=True, retrieve=retrieve)
    took = f"{clock() - started:.1f} s"
    if result.status == "disabled":
        return True, "Vault search: off here"
    if result.status == "ok":
        return True, f"Vault search: answered in {took} (limit {vault_context.WAIT_S:.0f} s)"
    return False, f"Vault search: FAILED after {took} ({vault_context.KINDS.get(result.code, ('vault_unavailable',))[0]})"


if __name__ == "__main__":
    good, line = check()
    print(line)
    sys.exit(0 if good else 1)
