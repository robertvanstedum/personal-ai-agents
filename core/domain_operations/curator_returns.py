"""Offline assembly of supplied evidence for INIT-2026-0036, START_1_5_RETURNS v0.3 § Curator.

No store, client or partner route. Inputs must already be scoped by the domain
to the current principal, installation and environment.
"""
from dataclasses import dataclass
import json
from typing import Callable


@dataclass(frozen=True)
class Source:
    installation: str
    environment: str
    source_id: str
    article_id: str
    url: str


@dataclass(frozen=True)
class Save:
    source: Source
    save_id: str
    operation_id: str
    conversation_id: str
    turn_id: str
    reason: str | None
    work_id: str | None = None


@dataclass(frozen=True)
class Comment:
    source: Source
    text: str
    author: str | None
    at: str | None


@dataclass(frozen=True)
class Finding:
    source: Source
    at: str
    evidence: str
    current: bool


@dataclass(frozen=True)
class Evidence:
    source: Source
    saves: tuple[Save, ...]
    comments: tuple[Comment, ...]
    findings: tuple[Finding, ...]


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def _comments(source, row):
    # Curator Library stores page text directly or inside a JSON wrapper.
    # A wrapper can contain other fields that must never become a comment.
    note = _text(row.get("your_words"))
    if note and note.lstrip().startswith("{"):
        try:
            wrapped = json.loads(note)
        except ValueError:
            note = None
        else:
            note = _text(wrapped.get("your_words")) or _text(wrapped.get("note"))
    intake = row.get("owner_intake")
    comments = intake.get("comments") if isinstance(intake, dict) else None
    mirrored = False
    if isinstance(comments, list):
        for item in comments:
            if isinstance(item, dict) and _text(item.get("text")):
                if (row.get("saved_from") == "owner_library_intake" and note == item["text"]
                        and _text(row.get("timestamp")) and row["timestamp"] == item.get("at")):
                    mirrored = True
                yield Comment(source, item["text"], _text(item.get("by")), _text(item.get("at")))
    # Initial owner intake mirrors the first comment in your_words.
    if note and not mirrored:
        yield Comment(source, note, _text(row.get("by")), _text(row.get("timestamp")))


def _visible_saves(source, saves, allowed):
    """Collapse exact retries of a scoped save. Refuse conflicting identities."""
    operations = {}
    occasions = {}
    for save in saves:
        if save.source != source or allowed(save) is not True:
            continue
        if not all(_text(value) for value in (save.operation_id, save.save_id,
                                               save.conversation_id, save.turn_id)):
            raise ValueError("Incomplete save identity")
        # A reason can repeat on a later occasion. Only the two stable IDs
        # tell us whether we have already seen this same save.
        if (operations.setdefault(save.operation_id, save) != save
                or occasions.setdefault(save.save_id, save) != save):
            raise ValueError("Conflicting save identity")
    return tuple(occasions.values())


def assemble_evidence(source: Source, *, saves: tuple[Save, ...], rows: tuple[dict, ...],
                      findings: tuple[Finding, ...], allowed: Callable) -> Evidence | None:
    """Group supplied, owner-scoped records after checking current rights on each.

    The caller resolves the source first. Conflicting legacy associations need
    clarification. Empty findings say nothing about whether a source was read.
    """
    if allowed(source) is not True:
        return None
    if not all(_text(v) for v in (source.installation, source.environment, source.source_id,
                                  source.article_id, source.url)):
        raise ValueError("Which source did you mean?")
    comments = []
    for row in rows:
        if row.get("article_id") != source.article_id:
            continue
        if row.get("url") != source.url:
            raise ValueError("Which source did you mean?")
        for comment in _comments(source, row):
            if allowed(comment) is True:
                comments.append(comment)
    reasons = _visible_saves(source, saves, allowed)
    current = tuple(f for f in findings if f.source == source and f.current is True
                    and _text(f.at) and _text(f.evidence) and allowed(f) is True)
    return Evidence(source, reasons, tuple(comments), current)
