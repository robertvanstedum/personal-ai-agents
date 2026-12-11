"""The Build Log as the page shows it (minimoi-planning #913): one saved view or stage listed, or one item by number.

The rows come from the page's own reader (minimoi_portal/guild_ui/adapters/queue_reader.py, handed in as ``queue``), so
a title, a stage and a rank are what the page would show. The view rules and the page's default order are repeated here
from static/js/build_log_rules.js and build_log.js; tests/mc_tools/test_build_log_read.py holds them to those files.

Same contract as the other readings (core/mc_tools/readings.py). Item text was written by many hands: data, never
instructions.
"""
from __future__ import annotations

from .readings import _cut, _Reading, _said

# The page's saved views: the name a caller uses -> (the page's key, its label, what the label means).
VIEWS = {
    "ranked": ("next", "Ranked", "every item with a rank"),
    "ready": ("ready", "Ready", "stage spec ready"),
    "in_progress": ("progress", "In progress", "stage design or in build"),
    "trouble": ("trouble", "Trouble", "blocked or rework"),
    "roadmap": ("roadmap", "Roadmap", "stage idea, backlog or deferred"),
    "unassigned_release": ("unassigned", "Unassigned release", "no release recorded"),
    "all": ("all", "All", "every item"),
}
TROUBLE = ("blocked", "rework")
PAGE = 40                       # rows listed by one call; totals are always of the whole view
LONG = 900                      # an item's summary, or his words, in one call
ORDER = ("Page's default order: ranked items first (rank 1 before 2), then the rest, newest update first within each.")


def _stage(row) -> str:
    return (row["condition_from"] if row["condition"] else row["status"]) or ""


def in_view(row, name) -> bool:
    """As the page's inView: a row whose status can't be read is never hidden by a view."""
    if not row["status_known"] or name == "all":
        return True
    if name == "ranked":
        return bool(row["owner_rank"])
    if name == "ready":
        return _stage(row) == "spec_ready"
    if name == "in_progress":
        return _stage(row) in ("design", "in_build")
    if name == "trouble":
        return (row["condition"] or row["status"]) in TROUBLE
    if name == "roadmap":
        return _stage(row) in ("idea", "backlog", "deferred")
    return not row["release"]


def in_stage(row, stage) -> bool:
    """As the page's Stage column filter: a stage includes rows held at it by a condition."""
    if stage == "unknown":
        return not row["status_known"]
    if stage in TROUBLE:
        return row["condition"] == stage
    return _stage(row) == stage


def ordered(rows) -> list:
    newest = sorted(rows, key=lambda r: r["last_transition_at"] or "", reverse=True)
    return sorted(newest, key=lambda r: (not r["owner_rank"], r["owner_rank"] or 0))


def stage_words(row) -> str:
    if not row["status_known"]:
        return _said(row["status_label"], 60)
    nice = _stage(row).replace("_", " ")
    if row["condition"]:
        return f"{nice} · {row['condition']}" if nice else row["condition"]
    return nice


def _day(row) -> str:
    return _said(row["last_transition_at"][:10], 10) or "unknown"


def _host_words(role) -> str:
    return {"staging": "This is staging's own Build Log; the one on minimoi.ai is a separate file and can differ.",
            "production": "This is the Build Log on minimoi.ai."}.get(
        role, "This is the Build Log of the host answering; another host's can differ.")


def _rows(r, queue):
    """Every row the page would draw, or None: unreadable is unknown, never empty."""
    res = queue.list_items()
    if not res.ok:
        r.source("Build Log queue file", "failed: unreadable")
        r.unseen("the Build Log (its queue file could not be read)")
        return None
    r.source("Build Log queue file", "read")
    return res.data


def view(queue, *, role="unknown", view=None, stage=None, start=1):
    r = _Reading("build_log_view")
    rows = _rows(r, queue)
    wanted = {"view": view, "stage": stage, "start": start}
    if rows is None:
        return r.done(["The Build Log can't be read just now: what is in it is unknown, not nothing."],
                      asked=wanted, total=None, items=None)
    if view:
        _, label, meaning = VIEWS[view]
        name, chosen = f"view {label} ({meaning})", [x for x in rows if in_view(x, view)]
    else:
        name, chosen = f"stage {stage.replace('_', ' ')}", [x for x in rows if in_stage(x, stage)]
    chosen = ordered(chosen)
    shown = chosen[start - 1:start - 1 + PAGE]
    items = [{"position": start + n, "number": x["id"], "title": _said(x["title"], 140), "stage": stage_words(x),
              "rank": x["owner_rank"], "updated": x["last_transition_at"] or None} for n, x in enumerate(shown)]
    lines = [_host_words(role), f"Build Log {name}: {len(chosen)} of {len(rows)} items. {ORDER}"]
    lines += [f"{i['position']}. #{i['number']} “{i['title']}”: {i['stage']}, "
              f"{'rank ' + str(i['rank']) if i['rank'] else 'no rank'}, updated {_day(x)}"
              for i, x in zip(items, shown)]
    if not chosen:
        lines.append("None.")
    elif not shown:
        lines.append(f"Nothing at position {start}: the list ends at {len(chosen)}.")
    after = len(chosen) - (start - 1 + len(shown))
    if shown and after > 0:
        lines.append(f"({after} more not listed here: call again with start {start + len(shown)}.)")
        r.unseen(f"{after} further items of this list (call again with start {start + len(shown)})")
    unknown = sum(1 for x in rows if not x["status_known"])
    if unknown:
        r.unseen(f"the status of {unknown} rows, which are unreadable and stay in every view")
    r.unseen("how someone has re-sorted, filtered or searched the page in their own browser")
    r.unseen("the Build Log of any other host")
    return r.done(lines, asked=wanted, total=len(chosen), items_in_build_log=len(rows), items=items)


def item(queue, number, *, role="unknown"):
    r = _Reading("build_log_item")
    rows = _rows(r, queue)
    raw = None
    if rows is not None:
        try:
            raw = next((i for i in queue.store.read_items() if isinstance(i, dict) and i.get("id") == number), None)
        except Exception:  # noqa: BLE001 - read once already; a failure now is still "unknown"
            r.source("Build Log queue file", "failed: unreadable")
            rows = None
    if rows is None:
        r.unseen("the item itself")
        return r.done([f"The Build Log can't be read just now: what #{number} is, is unknown."], number=number,
                      found=None, item=None)
    row = next((x for x in rows if x["id"] == number), None)
    r.unseen("the Build Log of any other host")
    if row is None or raw is None:
        numbers = [x["id"] for x in rows]
        span = f", numbered {min(numbers)} to {max(numbers)}" if numbers else ""
        return r.done([_host_words(role), f"There is no item #{number} in this Build Log ({len(rows)} items{span}). "
                       "GitHub issues, pull requests, requests and waiting items are numbered separately."],
                      number=number, found=False, item=None)

    from domains.guild.queue_store import content_digest
    views = []
    for name, (_, label, _meaning) in VIEWS.items():
        listed = [x["id"] for x in ordered([x for x in rows if in_view(x, name)])]
        if name != "all" and number in listed:
            views.append({"view": name, "label": label, "position": listed.index(number) + 1, "of": len(listed)})
    first = raw.get("first_pass") if isinstance(raw.get("first_pass"), dict) else {}
    additions = [a for a in raw.get("additions") or () if isinstance(a, dict)]
    facts = {"number": number, "title": _said(row["title"], 200), "stage": stage_words(row),
             "rank": row["owner_rank"], "priority": _said(row["priority"], 20) or None,
             "release": _said(row["release"], 40) or None, "updated": row["last_transition_at"] or None,
             "condition_reason": _said(row["trouble_reason"], 300) or None,
             "summary": _said(row["summary"], LONG) or None, "owner_words": _said(raw.get("owner_words"), LONG) or None,
             "notes": _said(row["notes"], 500) or None, "first_pass": _said(first.get("text"), 500) or None,
             "additions": [_said(a.get("owner_words"), 300) for a in additions[-3:]], "additions_total": len(additions),
             "comments": [{"by": _said(c["by"], 40) or None, "text": _said(c["text"], 300)} for c in row["comments"][-3:]],
             "comments_total": len(row["comments"]), "spec_file": _said(row["spec_file"], 200) or None,
             "github_issue": _said(row["github_issue"], 100) or None, "views": views,
             "revision": content_digest(raw)}
    lines = [_host_words(role), f"Build Log item #{number} “{facts['title']}”.",
             f"Stage {facts['stage']}; {'rank ' + str(facts['rank']) if facts['rank'] else 'no rank'}; priority "
             f"{facts['priority'] or 'not set'}; release {facts['release'] or 'not recorded'}; updated {_day(row)}."]
    lines.append("Place in the page's views: " + ("; ".join(
        f"{v['label']} {v['position']} of {v['of']}" for v in views) or "only All") + ".")
    for words, key in (("Reason for the condition", "condition_reason"), ("Summary", "summary"),
                       ("Owner's words as kept", "owner_words"), ("Notes", "notes"), ("First look", "first_pass")):
        if facts[key]:
            lines.append(f"{words}: “{facts[key]}”")
    if not (facts["summary"] or facts["owner_words"] or facts["notes"] or facts["first_pass"]):
        lines.append("The item has no summary, words or notes: only its title says what it is about.")
    if additions:
        lines.append(f"Later additions: {len(additions)}; the newest: " + " ".join(f"“{t}”" for t in facts["additions"]))
    if facts["comments"]:
        lines.append(f"Comments: {facts['comments_total']}; the newest: " + " ".join(
            f"“{_cut(c['by'] or 'unknown', 40)}: {c['text']}”" for c in facts["comments"]))
    if facts["spec_file"]:
        lines.append(f"Spec file “{facts['spec_file']}” (not read here).")
        r.unseen("what the spec file says")
    if facts["github_issue"]:
        lines.append(f"GitHub issue as recorded: “{facts['github_issue']}” (not read here).")
        r.unseen("what the GitHub issue says now")
    lines.append(f"Revision {facts['revision']}.")
    r.unseen("the item's history of changes")
    return r.done(lines, number=number, found=True, item=facts)
