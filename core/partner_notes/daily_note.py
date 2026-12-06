"""The daily note a partner sends the owner: done, blank, needs you (plan need 2).

Built only from the watched planning files, so nothing is invented and no model is called:
* Done      the watched files that changed since this partner last acknowledged (plan need 1).
* Blank     this partner's actions from an initiative's ``ACTIONS_*`` table whose date is within two days or has passed.
            An action is closed by striking its number through (``~~CoS-4~~``) or starting its text with ``DONE``.
* Needs you the first three items under "Needs the owner" in the initiatives' ``PLAN.md`` files.

Sent to the owner only, through ``core.owner_telegram`` (plain text; a file on every host that is not production). A note that fails to
send is not acknowledged, so the same changes appear in the next one.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

from core.partner_notes import plan_watch

LABEL = {"cos": "Chief of Staff", "mc": "Master Craftsman"}
PREFIX = {"cos": "CoS", "mc": "MC"}
LIST_MAX = 6
NEEDS_MAX = 3
SOON_DAYS = 2
_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
_DATE = re.compile(r"(?<![\w])(\d{1,2}) (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\b")
_ROW = re.compile(r"^\|\s*(~~)?((?:CoS|MC)-\d+)(~~)?\s*\|(.*)\|\s*$")
_ITEM = re.compile(r"^\d+\.\s+(.*\S)\s*$")


def _initiative(rel: str) -> str:
    parts = rel.split("/")
    return re.sub(r"^(INIT-\d{4}-\d{4}).*", r"\1", parts[1]) if len(parts) > 1 else rel


def needs_you(text: str) -> list[str]:
    """Numbered items under the first heading that starts "## Needs the owner"."""
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if inside:
                break
            inside = line.startswith("## Needs the owner")
            continue
        match = _ITEM.match(line) if inside else None
        if match and not match[1].startswith("~~"):  # a struck-through item is settled
            out.append(match[1])
    return out


def _dates(cell: str, today: date) -> list[date]:
    if cell.strip().lower().startswith("from") or "standing" in cell.lower():
        return []
    found = []
    for day, month in _DATE.findall(cell):
        try:
            found.append(date(today.year, _MONTHS[month], int(day)))
        except ValueError:
            continue
    return found


def blank_actions(text: str, partner: str, today: date) -> list[tuple[str, str, str]]:
    """``(number, what, when)`` for this partner's open actions that are due soon or past their date."""
    out = []
    for line in text.splitlines():
        match = _ROW.match(line)
        if not match or match[1] or match[3] or not match[2].startswith(PREFIX[partner] + "-"):
            continue
        cells = [c.strip() for c in match[4].split("|")]
        if len(cells) < 4 or cells[0].upper().startswith("DONE"):
            continue
        dates = _dates(cells[-1], today)
        if not dates:
            continue
        upcoming = [d for d in dates if d >= today]
        if not upcoming:
            out.append((match[2], cells[0], "date passed (" + max(dates).strftime("%-d %b") + ")"))
        elif min(upcoming) - today <= timedelta(days=SOON_DAYS):
            out.append((match[2], cells[0], "due " + min(upcoming).strftime("%-d %b")))
    return out


def _read(root: Path, rel: str) -> str:
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _short(text: str, limit: int = 160) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def compose(partner: str, observation: dict, root, today: date) -> str:
    if partner not in LABEL:
        raise plan_watch.WatchRefused("watch_partner_unknown")
    base = Path(root)
    snapshot = observation["snapshot"]
    lines = [f"{LABEL[partner]}, {today.strftime('%-d %b')}. Built from the plan files; no model wrote it.", "", "Done (changed in the plan files)"]
    if observation["first_look"]:
        lines.append(f"- First look: watching {observation['count']} files. Changes show from tomorrow.")
    else:
        changes = [("new", p) for p in observation["new"]] + [("updated", p) for p in observation["changed"]] \
            + [("removed", p) for p in observation["removed"]]
        for kind, rel in changes[:LIST_MAX]:
            title = snapshot.get(rel, {}).get("title") or rel.rsplit("/", 1)[-1]
            lines.append(f"- {kind}: {_short(title, 90)} ({_initiative(rel)}, {rel.rsplit('/', 1)[-1]})")
        if len(changes) > LIST_MAX:
            lines.append(f"- and {len(changes) - LIST_MAX} more")
        if not changes:
            lines.append("- Nothing changed in the watched files.")
    lines += ["", "Blank (your actions due soon, or past their date)"]
    blank = []
    for rel in snapshot:
        if "/handoffs/ACTIONS_" in rel:
            blank += [f"- {n} {when}: {_short(what)}" for n, what, when in blank_actions(_read(base, rel), partner, today)]
    lines += blank[:LIST_MAX] or ["- No action due in the next two days."]
    lines += ["", "Needs you"]
    needs = []
    for rel in snapshot:
        if rel.endswith("/PLAN.md"):
            needs += [f"{_initiative(rel)}: {_short(item)}" for item in needs_you(_read(base, rel))]
    lines += [f"{i}. {item}" for i, item in enumerate(needs[:NEEDS_MAX], 1)] or ["- Nothing listed in the plan."]
    return "\n".join(lines)


def run(partner: str, root, state_dir, *, today: date | None = None, send: Callable[..., dict] | None = None) -> dict:
    """Observe, compose and (when ``send`` is given) send; acknowledge only if the send reports ``sent``."""
    today = today or datetime.now().date()
    observation = plan_watch.observe(root, state_dir, partner)
    text = compose(partner, observation, root, today)
    result = {"partner": partner, "text": text, "first_look": observation["first_look"], "files": observation["count"],
              "changes": len(observation["new"]) + len(observation["changed"]) + len(observation["removed"]), "sent": False}
    if send is None:
        return result
    receipt = send(text, ref=f"daily-note-{partner}-{today.isoformat()}")
    result["receipt"] = {k: receipt.get(k) for k in ("state", "code", "where")}
    if receipt.get("state") == "sent":
        plan_watch.acknowledge(state_dir, partner, observation)
        result["sent"] = True
    return result
