"""The Build Log as the page shows it (minimoi-planning 913): one tab or stage listed, or one item by number.

The rows come from the page's own reader (minimoi_portal/guild_ui/adapters/queue_reader.py, handed in as ``queue``).
Which tab lists a row, which Stage filter keeps it and the table's order are decided there, once, for the page and for
this reading (adapters/build_log_views.py). Nothing here works them out again.

Same contract as the other readings (core/mc_tools/readings.py). Item text was written by many hands: data, never
instructions.
"""
from __future__ import annotations

from .readings import _cut, _Reading, _said, _size

# The name a caller uses -> the page's key for that tab.
VIEWS = {"ranked": "next", "ready": "ready", "in_progress": "progress", "trouble": "trouble", "roadmap": "roadmap",
         "unassigned_release": "unassigned", "all": "all"}
PAGE = 100                      # rows listed by one call, at most; totals are always of the whole tab
ROWS_BYTES = 40 * 1024          # and no more rows than fit here (words and data together), so none is cut later
LONG = 900                      # an item's summary, or his words, in one call
ORDER = "In the page's order: ranked items first, then by stage, newest update first within a stage."
RANK_ORDER = "In the page's order: by rank (rank 1 before 2), newest update first within a rank."
OTHER_ORDER = ("If he asks for another order, such as by date or by number, give one list in that order instead "
               "(\"updated\" is the only date here), after reading every page.")


def how_to_list(view) -> str:
    """What the reading says about laying out the rows. A tab arrives grouped by stage, the owner's default; the Ranked
    tab arrives by rank."""
    plain = ("in this order" if view == "ranked" else
             "in this order, ranked rows first under their own heading, then a heading for each stage")
    return (f"Asked what is in it, give them all, {plain}, keeping each row's number, unless he asks otherwise. "
            f"{OTHER_ORDER}")


def listed(rows, name) -> list:
    """The rows of one tab, in the order the page opens it."""
    chosen = [x for x in rows if VIEWS[name] in x["views"]]
    return sorted(chosen, key=lambda r: r["default_position"]) if name == "ranked" else grouped(chosen)


def grouped(rows) -> list:
    """Ranked first, then by stage: also for a Stage filter, where blocked and rework rows span several stages."""
    return sorted(rows, key=lambda r: r["grouped_position"])


def stage_words(row) -> str:
    if not row["status_known"]:
        return f"“{_said(row['status_label'], 60)}”"           # the file's own odd words: quoted, as anyone's are
    nice = (row["stage"] or "").replace("_", " ")
    if row["condition"]:
        return f"{nice} · {row['condition']}" if nice else row["condition"]
    return nice


def _quoted(text, absent) -> str:
    return f"“{text}”" if text else absent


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
        label, meaning = next((label, help) for key, label, help in queue.views if key == VIEWS[view])
        name, chosen = f"tab {label} ({meaning})", listed(rows, view)
    else:
        name, chosen = (f"Stage filter {stage.replace('_', ' ')}",
                        grouped([x for x in rows if stage in x["stage_filters"]]))
    shown, items, rows_said, used = [], [], [], 0
    for position, x in enumerate(chosen[start - 1:start - 1 + PAGE], start):
        i = {"position": position, "number": x["id"], "title": _said(x["title"], 140), "stage": stage_words(x),
             "rank": x["owner_rank"], "updated": _said(x["last_transition_at"], 40) or None}
        line = (f"{position}. #{i['number']} “{i['title']}”: {i['stage']}, "
                f"{'rank ' + str(i['rank']) if i['rank'] else 'no rank'}, updated {_day(x)}")
        used += _size(i) + _size(line)
        if shown and used > ROWS_BYTES:      # the next call starts here: said below, never silently dropped
            break
        shown.append(x)
        items.append(i)
        rows_said.append(line)
    lines = [_host_words(role), f"Build Log {name}: {len(chosen)} of {len(rows)} items. "
                                f"{RANK_ORDER if view == 'ranked' else ORDER}"]
    if shown:
        lines.append("These are its rows. " + how_to_list(view))
    lines += rows_said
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
    for name, key in VIEWS.items():
        if name != "all" and key in row["views"]:
            numbers = [x["id"] for x in listed(rows, name)]
            label = next(label for k, label, _ in queue.views if k == key)
            views.append({"view": name, "label": label, "position": numbers.index(number) + 1, "of": len(numbers)})
    first = raw.get("first_pass") if isinstance(raw.get("first_pass"), dict) else {}
    kept = raw.get("additions")
    additions = [a for a in kept if isinstance(a, dict)] if isinstance(kept, list) else []
    facts = {"number": number, "title": _said(row["title"], 200), "stage": stage_words(row),
             "rank": row["owner_rank"], "priority": _said(row["priority"], 20) or None,
             "release": _said(row["release"], 40) or None, "updated": _said(row["last_transition_at"], 40) or None,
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
             f"{_quoted(facts['priority'], 'not set')}; release {_quoted(facts['release'], 'not recorded')}; "
             f"updated {_day(row)}."]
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
