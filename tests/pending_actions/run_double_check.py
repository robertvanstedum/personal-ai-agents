#!/usr/bin/env python3
"""Slice 1 double-check. Grok and Claude Code run this same file.

From the repository root:

    python3 tests/pending_actions/run_double_check.py

The project interpreter is the one that has pytest, for example
``ai-env/bin/python`` in the main checkout. This run does not use the
network, a voice provider, or AWS. It does not collect the suite that
needs PIL.

What a pass covers:

B1. A draft flag reaches the worker thread, and an acting tool is refused
    for Master Craftsman and for Chief of Staff.
B2. A typed yes with nothing waiting is not consumed, and ``yes S-XXXX``
    still parses as a send card. The server decides the action is last.
B3. A ticket or a document is not parked.
B4. Chief of Staff does not save an agent message. A failed send stays waiting.
B5. The empty-subject rule and the longer sentences from the review.
B6. Native write and exec are not stopped by the draft guard.

The neighbouring direct-path copy check and the send-card tests run too.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = (
    "tests/pending_actions/test_slice1.py",
    "tests/realtime_voice/test_no_copy.py",
    "tests/guild/shop_floor/test_send_cards.py",
)


def main() -> int:
    try:
        import pytest
    except ImportError:
        print("pytest is not installed for this interpreter.", file=sys.stderr)
        return 2
    print("Slice 1 double-check. No network and no voice spend.")
    for path in FILES:
        print(" ", path)
    return pytest.main([*FILES, "-q", "--tb=short"], plugins=[])


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    raise SystemExit(main())
