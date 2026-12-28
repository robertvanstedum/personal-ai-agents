"""Offline Curator return for INIT-2026-0036 START_1_5_RETURNS v0.3.

The domain supplies scoped sources and chronological saves. No Library access,
routing, model, or persistent index. The caller provides current record checks.
"""
from dataclasses import dataclass
import unicodedata

from .curator_returns import Evidence, Finding, Source, assemble_evidence
from .first_save import SavedItem
from .return_context import Conversation


@dataclass(frozen=True)
class LibraryInput:
    source: Source
    title: str
    items: tuple[SavedItem, ...]
    rows: tuple[dict, ...]
    findings: tuple[Finding, ...]


@dataclass(frozen=True)
class Return:
    evidence: Evidence
    occasions: tuple[SavedItem, ...]


def _fold(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().split())


def recall(reader: Conversation, query: str, candidates: tuple[LibraryInput, ...], *, allowed):
    """Resolve a title, URL or saved reason for a new conversation without an ID.

    Return only visible evidence in original order. A partial title can be
    ambiguous. Ask for clarification without enumerating private sources.
    The domain must serialize the final check and delivery with withdrawal.
    """
    if not isinstance(query, str) or len(query) > 300 or not _fold(query):
        raise ValueError("Please give a title, URL or reason.")
    needle = _fold(query)
    def visible(item):
        return allowed(reader, item) is True
    matches = []
    for group in candidates:
        source = group.source
        if (source.installation, source.environment) != (reader.installation, reader.environment):
            continue
        if not visible(source):
            continue
        items = {}
        for item in group.items:
            origin = item.origin
            if ((origin.installation, origin.environment, origin.principal) !=
                    (reader.installation, reader.environment, reader.principal)
                    or item.save.source != source or not visible(item) or not visible(item.save)):
                continue
            if (origin.conversation_id != item.save.conversation_id
                    or items.setdefault(item.save.save_id, item) != item):
                raise ValueError("Conflicting save identity")
        fields = [group.title, source.url, *(i.save.reason or "" for i in items.values())]
        if any(needle in _fold(field) for field in fields):
            matches.append((group, items))
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("Which source did you mean?")
    group, items = matches[0]
    evidence = assemble_evidence(group.source, saves=tuple(i.save for i in items.values()),
                                 rows=group.rows, findings=group.findings, allowed=visible)
    if evidence is None:
        return None
    occasions = tuple(items[s.save_id] for s in evidence.saves)
    # A hidden reason must never serve as a way to find an otherwise visible source.
    fields = [group.title, group.source.url, *(s.reason or "" for s in evidence.saves)]
    if not any(needle in _fold(field) for field in fields):
        return None
    if not all(visible(x) for x in (*occasions, *evidence.saves, *evidence.comments,
                                    *evidence.findings, group.source)):
        return None
    return Return(evidence, occasions)
