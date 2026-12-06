"""The board note for one initiative's PLAN.md, composed the same way every time (plan need 8).

Chief of Staff keeps one note per active initiative on the Guild board, written only in an owner turn (the bound ``cos_board``
tool; the owner settled that on 6 Dec 2026). This module only *composes* the text from a PLAN.md; it reads, never writes, and holds
no board key. The partner saves or updates the note itself, finding an earlier one by its ``key`` (the first line's prefix).

Shape (under ``LIMIT`` characters):
  PLAN INIT-NNNN-NNNN: <title>
  <one line per track: its name and its week 1 cell>
  Needs you: <the first three open items under "## Needs the owner">
  <path to PLAN.md>
Label ``decide`` when an open item starts with "Decide", else ``fyi``.
"""
from __future__ import annotations

import re
from pathlib import Path

from core.partner_notes.daily_note import needs_you

LIMIT = 600
FILE_MAX = 200_000
_ID = re.compile(r"(INIT-\d{4}-\d{4})")
_TITLE = re.compile(r"^#\s+(?:Plan:\s*)?(.*\S)\s*$")
_TRACK = re.compile(r"^\|\s*\*\*([^*|]+)\*\*\s*\|[^|]*\|([^|]*)\|")


def _flat(text: str) -> str:
    text = re.sub(r"`|\*\*|~~", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _cut(text: str, limit: int) -> str:
    text = _flat(text)
    return text if len(text) <= limit else text[: max(limit - 1, 1)].rstrip() + "…"


def tracks(text: str) -> list[tuple[str, str]]:
    return [(_flat(m[1]), _flat(m[2])) for m in map(_TRACK.match, text.splitlines()) if m]


def compose(rel_path: str, text: str) -> dict:
    """``rel_path`` like ``initiatives/INIT-2026-0026-minimoi-1-3/PLAN.md``. Raises ValueError when no initiative id is in it."""
    found = _ID.search(rel_path)
    if not found:
        raise ValueError("no_initiative_id")
    initiative = found[1]
    title = next((m[1] for m in map(_TITLE.match, text.splitlines()[:5]) if m), initiative)
    key = f"PLAN {initiative}"
    head = f"{key}: {_cut(title, 80)}"
    items = needs_you(text)[:3]
    needs = "Needs you: " + ("; ".join(_cut(i, 90) for i in items) if items else "nothing this week")
    lines = [f"{name}: {_cut(cell, 70)}" for name, cell in tracks(text)]
    while True:
        body = "\n".join([head, *lines, needs, rel_path])
        if len(body) <= LIMIT or not lines:
            break
        lines = [ln[: max(len(ln) - 10, 20)].rstrip() + "…" if len(ln) > 20 else ln for ln in lines]
        if len(lines[0]) <= 20:
            break
    if len(body) > LIMIT:
        needs = _cut(needs, LIMIT - len(head) - len(rel_path) - 4)
        body = "\n".join([head, needs, rel_path])[:LIMIT]
    decide = any(i.lstrip().lower().startswith("decide") for i in items)
    return {"initiative": initiative, "key": key, "label": "decide" if decide else "fyi", "text": body}


def compose_all(root) -> list[dict]:
    """One note per ``initiatives/*/PLAN.md`` under ``root`` (the planning mirror). Symlinks and big files are skipped."""
    base = Path(root)
    out = []
    for path in sorted(base.glob("initiatives/*/PLAN.md")):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > FILE_MAX:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            out.append(compose(path.relative_to(base).as_posix(), text))
        except (OSError, ValueError):
            continue
    return out
