"""The Build Log's saved views, Stage filter and default order: the one rule (minimoi-planning 913).

The page and Master Craftsman's reading tool both take a row's views from here, through the queue reader
(queue_reader.normalize), so a tab and what MC is told about it cannot differ. The page's script only reads
``views``, ``stage_filters``, ``default_position``, ``grouped_position`` and ``stage_place`` off each row.
"""
from __future__ import annotations

# The tabs, in the page's order: (key, label, what the tab's tooltip says).
VIEWS = (
    ("next", "Ranked", "All ranked items, grouped by rank; ties are allowed"),
    ("ready", "Ready", "Stage spec ready, with or without a condition"),
    ("progress", "In progress", "Stage design or in build, with or without a condition"),
    ("trouble", "Trouble", "Condition blocked or rework: stays here until the condition is cleared"),
    ("roadmap", "Roadmap",
     "Stage idea, backlog or deferred, with or without a condition (deferred is paused, never done)"),
    ("unassigned", "Unassigned release", "No explicit release recorded"),
    ("all", "All", "Every item, including done, cancelled and superseded"),
)


# The stages in path order: the order of the groups when a tab is listed by status.
STAGE_PATH = ("idea", "design", "backlog", "spec_ready", "in_build", "done", "deferred", "cancelled", "superseded")


def views_of(row) -> list[str]:
    """The tabs that list this row, by the stage it holds (an item blocked in build is in "In progress" and in
    "Trouble"). A row whose status can't be read is never hidden by a tab."""
    if not row["status_known"]:
        return [key for key, _, _ in VIEWS]
    stage, condition = row["stage"], row["condition"]
    holds = {
        "next": bool(row["owner_rank"]),
        "ready": stage == "spec_ready",
        "progress": stage in ("design", "in_build"),
        "trouble": bool(condition),
        "roadmap": stage in ("idea", "backlog", "deferred"),
        "unassigned": not row["release"],
        "all": True,
    }
    return [key for key, _, _ in VIEWS if holds[key]]


def stage_filters_of(row) -> list[str]:
    """The values of the Stage column filter that keep this row: its stage (also under a condition), its condition,
    or "unknown"."""
    if not row["status_known"]:
        return ["unknown"]
    return [v for v in (row["stage"], row["condition"]) if v]


def _stage_place(row) -> int:
    """One place for each block a tab can show, so no two blocks mix: the stages, then a condition recorded without a
    stage (blocked, rework), then any other row without one, then rows that can't be read."""
    past = len(STAGE_PATH)
    if not row["status_known"]:
        return past + 3
    if row["stage"] in STAGE_PATH:
        return STAGE_PATH.index(row["stage"])
    return past + {"blocked": 0, "rework": 1}.get(row.get("condition"), 2)


def place(rows) -> None:
    """Each row's place in the orders the page and the reading share.

    ``default_position``: ranked items first (rank 1 before 2), then the rest, newest update first.
    ``grouped_position``: ranked items first, then the rest by stage in path order, newest update first within a stage.
    This is how a tab opens (the owner's choice, 11 Dec 2026); the Ranked tab keeps ``default_position``.
    ``stage_place``: the row's block along the path, for sorting the Stage column. Unreadable rows come last.
    """
    newest = sorted(rows, key=lambda r: r["last_transition_at"], reverse=True)
    plain = sorted(newest, key=lambda r: (not r["owner_rank"], r["owner_rank"] or 0))
    for n, row in enumerate(plain, 1):
        row["default_position"] = n
        row["stage_place"] = _stage_place(row)
    grouped = sorted(plain, key=lambda r: (False, 0) if r["owner_rank"] else (True, r["stage_place"]))
    for n, row in enumerate(grouped, 1):
        row["grouped_position"] = n
