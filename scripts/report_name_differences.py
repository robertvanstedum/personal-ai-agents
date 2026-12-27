#!/usr/bin/env python3
"""Read-only report of where today's code lists names differently from core/names.json.

Does not fail the build. Prints differences; short lists (who a connection admits)
are reported, not called faults. INIT-2026-0037, specs/names-and-ids.md.

The tested entry point is ``python -m core.names differences`` from the repository
root. This wrapper adds that root to sys.path so it can be run as a script too.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.names import main

if __name__ == "__main__":
    raise SystemExit(main(["differences"]))
