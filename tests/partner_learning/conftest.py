"""Isolate the private CLI's process settings during the combined staging tests. See partner-staging-baseline-p2.md."""
import os

import pytest


@pytest.fixture(autouse=True)
def preserve_creation_mask():
    """Restore the invoking process mask even on failure. The CLI still sets its own private output permissions."""
    # In production the CLI exits. In-process invocations must not affect unrelated services tested next.
    original = os.umask(0o077)
    os.umask(original)
    try:
        yield
    finally:
        os.umask(original)
