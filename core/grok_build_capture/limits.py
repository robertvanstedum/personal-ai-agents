"""Capture limits that current watcher functions actually enforce at 8bcc98812.

The consolidated spec sentence names 64 MiB source and 128 MiB normalized.
``core.memory_shelf.watchers`` retired the 64 MiB source hold for session capture.
This collector follows the functions: 2 GiB source ceiling, 128 MiB normalized,
32 MiB line limit. Tests may lower the numbers through the allowlist.
"""
from __future__ import annotations

import os

# Retired for session capture; kept only so the difference from the spec sentence is explicit.
LEGACY_SOURCE_BYTES = 64 << 20
LEGACY_SOURCE_CODE = "source_too_large"

DEFAULT_SOURCE_CEILING_BYTES = 2 << 30
DEFAULT_MAX_NORMALIZED_BYTES = 128 << 20
DEFAULT_MAX_LINE_BYTES = 32 << 20

SOURCE_CEILING_ENV = "MOI_CAPTURE_SOURCE_CEILING_BYTES"
MAX_NORMALIZED_ENV = "MOI_CAPTURE_MAX_NORMALIZED_BYTES"
MAX_LINE_ENV = "MOI_CAPTURE_MAX_LINE_BYTES"

SOURCE_OVER_CEILING = "source_over_ceiling"
NORMALIZED_TOO_LARGE = "normalized_too_large"
OVERSIZED_LINE = "oversized_line"


class LimitError(ValueError):
    """A size or budget hold. ``code`` is the fixed reason; content is never stored on the error."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _positive_env(name: str, default: int) -> int | None:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def source_ceiling(override: int | None = None) -> int | None:
    if override is not None:
        return override if type(override) is int and override > 0 else None
    return _positive_env(SOURCE_CEILING_ENV, DEFAULT_SOURCE_CEILING_BYTES)


def max_normalized_bytes(override: int | None = None) -> int | None:
    if override is not None:
        return override if type(override) is int and override > 0 else None
    return _positive_env(MAX_NORMALIZED_ENV, DEFAULT_MAX_NORMALIZED_BYTES)


def max_line_bytes(override: int | None = None) -> int | None:
    if override is not None:
        return override if type(override) is int and override > 0 else None
    return _positive_env(MAX_LINE_ENV, DEFAULT_MAX_LINE_BYTES)


def check_source_size(size: int, ceiling: int) -> None:
    if size > ceiling:
        raise LimitError(SOURCE_OVER_CEILING)


def check_normalized(nbytes: int, limit: int) -> None:
    if nbytes > limit:
        raise LimitError(NORMALIZED_TOO_LARGE)


def check_line(nbytes: int, limit: int) -> None:
    if nbytes > limit:
        raise LimitError(OVERSIZED_LINE)
