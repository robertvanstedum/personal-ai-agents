"""Authorized rendering of professional documents.

The plain-text reader stays limited to Markdown and ``.txt``. This module is
the separate path that extracts text from granted Word and PDF sources after
the same safety scan used for broker publication.
"""

from __future__ import annotations

from pathlib import PurePosixPath

from .confine import ALLOWED_EXTENSIONS, UnsupportedMedia

DOCUMENT_READ_EXTENSIONS: frozenset[str] = frozenset({".docx", ".pdf"})
READ_EXTENSIONS: frozenset[str] = ALLOWED_EXTENSIONS | DOCUMENT_READ_EXTENSIONS


def source_text(relative_path: str, raw: bytes) -> str:
    """Return readable text for a granted source. Does not widen UTF-8 decode."""
    suffix = PurePosixPath(relative_path).suffix.lower()
    if suffix in ALLOWED_EXTENSIONS:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsupportedMedia(relative_path) from exc
    if suffix not in DOCUMENT_READ_EXTENSIONS:
        raise UnsupportedMedia(relative_path)
    from core.shared_files.artifacts import inspect

    try:
        info = inspect(suffix.lstrip("."), raw)
    except ValueError as exc:
        raise UnsupportedMedia(relative_path) from exc
    if suffix == ".pdf":
        return "\n".join(page for page in info["pages"] if page)
    paragraphs = [part for part in info["paragraphs"] if part]
    if not paragraphs:
        raise UnsupportedMedia(relative_path)
    return "\n".join(paragraphs)


def is_readable_source(relative_path: str) -> bool:
    return PurePosixPath(relative_path).suffix.lower() in READ_EXTENSIONS
