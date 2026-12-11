"""Build Queue reads, through the queue store (domains/guild/queue_store.py).

The reader validates the file itself and never returns a false zero: a
missing, unreadable or malformed file makes the whole queue *unknown*. A row
with an unrecognised status, or with a field of the wrong type (an integer
``last_transition_at``, a list for ``spec_title``), is kept, marked unknown
and excluded from every count (review F2); its display fields are always
text, so one bad row never breaks a sort or a template. Every row carries
its ``item_digest``, which a Save sends back as the per-item unchanged-check
(spec §6.2).

The journal's open Checks are a read of their own: an unreadable journal is
*unknown*, never "no Checks" (review F3).
"""
from __future__ import annotations

import json
import re

from domains.guild import queue_store as qs

from . import build_log_views
from .contract import INVALID, READ_FAILED, SourceResult, live_ok, live_unknown
from .spec_author import spec_author


def spec_github(spec_file):
    """The spec's address on GitHub (main), when the file is in this repository's documents; None when it is not. Read time only, no network."""
    ref = _text(spec_file)
    if not ref:
        return None
    try:
        from ..references import ROOT, resolve
        path = resolve(ref)
        if not path:
            return None
        from urllib.parse import quote
        rel = path.relative_to(ROOT).as_posix()
        if rel.split("/", 1)[0] == "_working":
            return None             # private working files are never on GitHub
        return f"https://github.com/{REPO}/blob/main/" + quote(rel)
    except Exception:
        return None


REPO = "robertvanstedum/personal-ai-agents"
_ISSUE_URL = re.compile(r"https://github\.com/robertvanstedum/personal-ai-agents/issues/([0-9]{1,9})/?")
_ISSUE_NUMBER = re.compile(r"#?([0-9]{1,9})")


def issue_link(value):
    """The item's GitHub issue as ``{"href", "label"}``, or None when it is not
    an issue of this repository (Build Log item 177).

    Linked: a whole number (41), "41", "#41", or a full issues URL of this
    repository; all are labelled "#41". Anything else (another repository's
    URL, free text) is not turned into a link: the page shows it as text."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = str(value) if value > 0 else None
    elif isinstance(value, str):
        text = value.strip()
        m = _ISSUE_NUMBER.fullmatch(text) or _ISSUE_URL.fullmatch(text)
        number = m.group(1) if m else None
    else:
        number = None
    if not number or int(number) == 0:
        return None
    number = str(int(number))
    return {"href": f"https://github.com/{REPO}/issues/{number}", "label": f"#{number}"}


def _nice(value) -> str:
    return value.replace("_", " ") if isinstance(value, str) and value else "—"


def _fields_text(value) -> str:
    """An edit's before/after fields as text: 'title "a", issue "#4"'."""
    if isinstance(value, dict):
        parts = [f"{k.replace('_', ' ')} {json.dumps(v, ensure_ascii=False) if v is not None else 'empty'}"
                 for k, v in value.items()]
        return ", ".join(parts) or "nothing"
    if value is None:
        return "none"
    return str(value)


def history_text(e: dict) -> str:
    """One journal entry as a line of plain text (both Build Log pages; the
    legacy page prints it as text, never as HTML). Blocked and rework read as
    a condition: "set condition blocked (stage in build)", "cleared condition
    · in build"."""
    op = e.get("op")
    frm, to = e.get("from"), e.get("to")
    if op == "rank":
        line = f"Rank {frm if frm is not None else 'none'} → {to if to is not None else 'none'}"
        if e.get("shifted_by") is not None:
            line += f" (moved by a rank on #{e.get('shifted_by')})"
        return line
    if op == "create":
        return f"Created as {_nice(to)}"
    if op == "comment":
        return f"Comment: {e.get('comment') or ''}"
    if op == "edit":
        if isinstance(frm, dict) and isinstance(to, dict):
            # Only the fields that changed (the legacy form sends every filled field).
            changed = [k for k in to if frm.get(k) != to.get(k)]
            if not changed:
                return "Edited: no field changed"
            frm = {k: frm.get(k) for k in changed}
            to = {k: to.get(k) for k in changed}
        return f"Edited: {_fields_text(frm)} → {_fields_text(to)}"
    if op == "status":
        trouble_to = to in TROUBLE
        trouble_from = frm in TROUBLE
        stage = e.get("trouble_from")
        if trouble_to and frm == to:
            bits = []
            if e.get("stage_edit"):
                bits.append(f"stage now {_nice(stage)}")
            if e.get("reason_edit"):
                bits.append(f"reason {e.get('reason_from') or '—'} → {e.get('reason_to') or '—'}")
            return f"{_nice(to)}: " + ("; ".join(bits) or "saved again")
        if trouble_to:
            line = f"set condition {to}"
            if trouble_from:
                line = f"{frm} → {to}"
            if stage:
                line += f" (stage {_nice(stage)})"
            return line
        if trouble_from:
            return f"cleared condition {frm} · {_nice(to)}"
        return f"{_nice(frm)} → {_nice(to)}"
    return f"{op or 'change'}: {_fields_text(frm)} → {_fields_text(to)}"

STATUSES = qs.STATUSES
ACTIVE = ("spec_ready", "in_build")
TROUBLE = qs.TROUBLE            # blocked or rework (Guild 1.1 slice 2, spec §4.2)
_NONE = type(None)
# The type each display field may have on disk; anything else makes the row unknown.
FIELD_TYPES = {
    "spec_title": (str, _NONE),
    "summary": (str, _NONE),
    "spec_file": (str, _NONE),
    "last_transition_at": (str, _NONE),
    "blocked_reason": (str, _NONE),
    "github_issue": (str, int, _NONE),
    # Guild 1.1 slice 2 (spec §4.1-4.3): additive fields.
    "priority": (str, _NONE),
    "notes": (str, _NONE),
    "release": (str, _NONE),
    "trouble_reason": (str, _NONE),
    "trouble_from": (str, _NONE),
    "trouble_since": (str, _NONE),
    "owner_rank": (int, _NONE),
}
JOURNAL_EVIDENCE = f"{qs.JOURNAL_NAME} (queue store, read)"


def _validate(items) -> str | None:
    if not isinstance(items, list):
        return "expected a JSON list of items"
    for n, item in enumerate(items):
        if not isinstance(item, dict):
            return f"item {n} is not an object"
        if not isinstance(item.get("id"), int) or isinstance(item.get("id"), bool):
            return f"item {n} has no integer id"
    return None


def _status_label(raw) -> str:
    if raw is None:
        return "unknown status (missing)"
    if not isinstance(raw, str):
        return "unknown status (not text)"
    return f"unknown status '{raw}'"


def unknown_status_note(n: int) -> str | None:
    if not n:
        return None
    return f"{n} unknown row{'s' if n != 1 else ''} (status or fields unreadable)"


def field_problems(item: dict) -> list[str]:
    """Display fields whose on-disk type is wrong (bool is never a number here)."""
    bad = [name for name, allowed in FIELD_TYPES.items()
           if isinstance(item.get(name), bool) or not isinstance(item.get(name), allowed)]
    if "owner_rank" not in bad and item.get("owner_rank") is not None and not qs.valid_rank(item.get("owner_rank")):
        bad.append("owner_rank")                      # positive integer group, or absent
    return bad


def _text(value, *, allow_int: bool = False) -> str:
    """The value as display text; a value of the wrong type is shown as empty."""
    if allow_int and isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value if isinstance(value, str) else ""


def _comments(value) -> list[dict]:
    """The owner's comments (#882), oldest first, as display text; an entry of the wrong shape is left out."""
    if not isinstance(value, list):
        return []
    return [{"text": c["text"], "by": _text(c.get("by")), "at": _text(c.get("at"))}
            for c in value if isinstance(c, dict) and isinstance(c.get("text"), str)]


def normalize(item: dict) -> dict:
    raw = item.get("status")
    bad = field_problems(item)
    status_ok = isinstance(raw, str) and raw in STATUSES
    known = status_ok and not bad
    if bad:
        label = f"unknown row (bad {', '.join(bad)})"
    elif status_ok:
        label = raw.replace("_", " ")
    else:
        label = _status_label(raw)
    # Condition (#177 item 4): blocked and rework are shown as a condition next to
    # the stage rather than as a stage that replaces it. The underlying queue file
    # still stores them as a status (with trouble_from holding the real stage);
    # the reader exposes ``condition`` and ``condition_from`` for the UI.
    is_trouble = known and raw in TROUBLE
    condition = raw if is_trouble else ""
    # Only a real stage counts; a missing or odd trouble_from leaves it blank,
    # and the pages then ask the owner to choose one (never a silent default).
    tf = _text(item.get("trouble_from"))
    condition_from = tf if is_trouble and tf in STATUSES and tf not in TROUBLE else ""

    row = {
        "id": item["id"],
        "status": raw if known else None,
        "status_known": known,
        "raw_status": raw if isinstance(raw, str) else None,
        "status_label": label,
        "field_problems": bad,
        "title": _text(item.get("spec_title")) or _text(item.get("spec_file")) or "(untitled)",
        "summary": _text(item.get("summary")),
        "spec_file": _text(item.get("spec_file")),
        "github_issue": _text(item.get("github_issue"), allow_int=True),
        "release": _text(item.get("release")),
        "last_transition_at": _text(item.get("last_transition_at")),
        "blocked_reason": _text(item.get("blocked_reason")),
        "priority": _text(item.get("priority")),
        "notes": _text(item.get("notes")),
        "owner_rank": item.get("owner_rank") if qs.valid_rank(item.get("owner_rank")) else None,
        "spec_author": spec_author(item.get("spec_file")),       # read time, never stored; blank when absent
        "spec_github": spec_github(item.get("spec_file")),       # read time, never stored; None when the spec is not in the repository
        "trouble": is_trouble,
        "trouble_reason": _text(item.get("trouble_reason")) or (
            _text(item.get("blocked_reason")) if is_trouble and raw == "blocked" else ""),
        "trouble_from": _text(item.get("trouble_from")),
        "trouble_since": _text(item.get("trouble_since")),
        "condition": condition,
        "condition_from": condition_from,
        # The stage shown and saved: under a condition, the stage it holds.
        "stage": condition_from if is_trouble else (raw if known else ""),
        "github_link": issue_link(item.get("github_issue")),
        "comments": _comments(item.get("comments")),
        "item_digest": qs.item_digest(item),
    }
    row["views"] = build_log_views.views_of(row)                    # the tabs that list it (913): one rule
    row["stage_filters"] = build_log_views.stage_filters_of(row)
    return row


def by_recent(row: dict) -> str:
    """Sort key for "most recent first": always text, so a sort never raises."""
    return _text(row.get("last_transition_at"))


class LiveBuildQueue:
    """list_items(statuses) / get_item(id) -> SourceResult; the store does the I/O."""

    views = build_log_views.VIEWS

    def __init__(self, store: "qs.QueueStore"):
        self.store = store

    @property
    def path(self):
        return self.store.path

    def _evidence(self) -> str:
        name = (self.store.path or "the queue file").rsplit("/", 1)[-1]
        return f"{name} (queue store, read)"

    def _all(self) -> SourceResult:
        evidence = self._evidence()
        try:
            raw = self.store.read_items()
        except qs.QueueUnavailable as exc:
            text = str(exc)
            reason = INVALID if "not valid JSON" in text or "not a list" in text else READ_FAILED
            return live_unknown(reason, text, evidence)
        except (OSError, UnicodeDecodeError) as exc:
            return live_unknown(READ_FAILED, f"queue unreadable: {type(exc).__name__}", evidence)
        problem = _validate(raw)
        if problem:
            return live_unknown(INVALID, problem, evidence)
        rows = [normalize(i) for i in raw]
        build_log_views.place(rows)
        res = live_ok(rows, evidence, fresh_for_s=300)
        res.rank_digest = qs.rank_digest(raw)
        res.note = unknown_status_note(sum(1 for i in res.data if not i["status_known"]))
        return res

    def list_items(self, statuses=None) -> SourceResult:
        res = self._all()
        if not res.ok:
            return res
        items = [i for i in res.data if statuses is None or (i["status_known"] and i["status"] in statuses)]
        out = SourceResult(**{**res.to_dict(), "data": items})
        out.rank_digest = res.rank_digest
        return out

    def journal(self, item_id: int) -> SourceResult:
        """The item's completed changes from the file journal (spec §4.4): the
        real principal. An unreadable journal is unknown, never "no history"."""
        try:
            found = self.store.item_journal(item_id)
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return live_unknown(READ_FAILED, f"journal unreadable ({type(exc).__name__})", JOURNAL_EVIDENCE)
        return live_ok(found, JOURNAL_EVIDENCE)

    def get_item(self, item_id: int) -> SourceResult:
        res = self._all()
        if not res.ok:
            return res
        found = next((i for i in res.data if i["id"] == item_id), None)
        return SourceResult(**{**res.to_dict(), "data": found})

    def checks(self) -> SourceResult:
        """Saves left uncertain and not yet marked checked (spec §6.3).

        An unreadable journal is unknown, never an empty list: an uncertain
        Save may be waiting in it (review F3)."""
        try:
            found = self.store.unresolved_checks()
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            return live_unknown(READ_FAILED, f"journal unreadable ({type(exc).__name__})", JOURNAL_EVIDENCE)
        return live_ok(list(found), JOURNAL_EVIDENCE)
