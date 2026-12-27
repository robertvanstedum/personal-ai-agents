"""The maker of MiniMoi platform ids (INIT-2026-0037, specs/names-and-ids.md).

Give it a kind, get back that kind's code, a hyphen and 32 lowercase hex from a
random unique id (version 4). It remembers nothing. A retry that must return the
same id is the room's job, not this maker's: nobody may rely on the maker for that.
An id grants nothing. No database and no network.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from core import names

_HEX32 = re.compile(r"^[0-9a-f]{32}$")
_THREAD_SHORT = re.compile(r"^[Tt]-[0-9a-fA-F]{8}$")
# The form services/partnership_tasks/action_log.py accepts today for a moved CoS row.
_IF = re.compile(r"^IF-[A-Za-z0-9_-]{1,64}$")
_PLATFORM = re.compile(r"^([a-z]{3})-([0-9a-f]{32})$")


class IdRefused(ValueError):
    """A definite refusal. ``code`` is the answer. Nothing was made."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ParsedId:
    """A read-back of an id. ``kind`` is the list key (``act``), ``code`` its prefix (``act-``)."""

    kind: str
    code: str
    hex: str
    form: str  # platform | thread_short | in_flight


def _key(kind: str) -> str:
    if not isinstance(kind, str) or not kind:
        raise IdRefused("unknown_kind")
    return kind[:-1] if kind.endswith("-") else kind


def make(kind: str) -> str:
    """Return ``<code>-`` and 32 lowercase hex.

    Guarantees: the kind is on the list and may be made; the hex is a new version-4
    unique id; the function stores nothing.
    Refuses: an unknown kind, and ``thr`` (a work thread is shown from an existing
    database id; no new one is ever made).
    Callers must not assume a second call with the same arguments returns the same id.
    """
    key = _key(kind)
    info = names.kinds().get(key)
    if info is None:
        raise IdRefused("unknown_kind")
    if info.get("make") is False:
        raise IdRefused("kind_not_made")
    return info["code"] + uuid.uuid4().hex


def parse(value: str, stored_kind: str | None = None) -> ParsedId:
    """Split a platform id into its kind and its 32 hex.

    Refuses an unknown kind, a wrong shape, capitals in the hex, or a stored kind
    that disagrees with the id. Does not accept ``T-`` or ``IF-``; use ``read``.
    """
    if not isinstance(value, str):
        raise IdRefused("wrong_shape")
    match = _PLATFORM.fullmatch(value)
    if match is None:
        if isinstance(value, str) and "-" in value:
            prefix, rest = value.split("-", 1)
            if rest != rest.lower() and re.fullmatch(r"[0-9A-Fa-f]{32}", rest):
                raise IdRefused("hex_not_lowercase")
        raise IdRefused("wrong_shape")
    key, hex32 = match.group(1), match.group(2)
    if key not in names.kinds():
        raise IdRefused("unknown_kind")
    if stored_kind is not None and _key(stored_kind) != key:
        raise IdRefused("kind_disagrees")
    info = names.kinds()[key]
    return ParsedId(kind=key, code=info["code"], hex=hex32, form="platform")


def read(value: str, stored_kind: str | None = None) -> ParsedId:
    """Read a platform id, or a ``T-`` / ``IF-`` form that is never made here."""
    if isinstance(value, str) and _THREAD_SHORT.fullmatch(value):
        if stored_kind is not None and _key(stored_kind) not in {"thr", "thread"}:
            raise IdRefused("kind_disagrees")
        return ParsedId(kind="thr", code="T-", hex=value[2:].lower(), form="thread_short")
    if isinstance(value, str) and _IF.fullmatch(value):
        if stored_kind is not None and _key(stored_kind) not in {"act", "if"}:
            raise IdRefused("kind_disagrees")
        return ParsedId(kind="act", code="IF-", hex=value[3:], form="in_flight")
    return parse(value, stored_kind=stored_kind)


def to_uuid(value: str) -> uuid.UUID:
    """The database's unique-id type. Kind is kept separately. No SQL."""
    parsed = parse(value)
    return uuid.UUID(hex=parsed.hex)


def from_uuid(kind: str, value: uuid.UUID) -> str:
    """Rebuild a platform id from a stored unique id and its stored kind."""
    key = _key(kind)
    info = names.kinds().get(key)
    if info is None:
        raise IdRefused("unknown_kind")
    if not isinstance(value, uuid.UUID):
        raise IdRefused("wrong_shape")
    built = info["code"] + value.hex
    return parse(built, stored_kind=key).code + value.hex


def show_thread(existing: uuid.UUID | str) -> str:
    """Show an existing work-thread unique id as ``thr-`` and 32 hex.

    Refuses to make a new id. A ``T-`` short reference is not enough to rebuild
    the 32 hex; read it with ``read``, do not pass it here.
    """
    if isinstance(existing, uuid.UUID):
        value = existing
    elif isinstance(existing, str) and _THREAD_SHORT.fullmatch(existing):
        raise IdRefused("kind_not_made")
    elif isinstance(existing, str):
        try:
            value = uuid.UUID(existing) if "-" in existing else uuid.UUID(hex=existing)
        except (ValueError, AttributeError) as exc:
            raise IdRefused("wrong_shape") from exc
    else:
        raise IdRefused("wrong_shape")
    return parse("thr-" + value.hex).code + value.hex
