#!/usr/bin/env python3
"""Read-only report of where today's code lists names differently from core/names.json.

Does not fail the build. Prints differences; short lists (who a connection admits)
are reported, not called faults. INIT-2026-0037, specs/names-and-ids.md.
"""
from core.names import main

if __name__ == "__main__":
    raise SystemExit(main(["differences"]))
