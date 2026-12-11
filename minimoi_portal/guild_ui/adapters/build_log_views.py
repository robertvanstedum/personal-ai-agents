"""The Build Log's saved views, Stage filter and default order: the one rule (minimoi-planning 913).

The page and Master Craftsman's reading tool both take a row's views from here, through the queue reader
(queue_reader.normalize), so a tab and what MC is told about it cannot differ. The page's script only reads
``views``, ``stage_filters`` and ``default_position`` off each row.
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


def place(rows) -> None:
    """``default_position`` on every row: the table's order before anyone sorts it. Ranked items first (rank 1 before
    2), then the rest, newest update first within each."""
    newest = sorted(rows, key=lambda r: r["last_transition_at"], reverse=True)
    for n, row in enumerate(sorted(newest, key=lambda r: (not r["owner_rank"], r["owner_rank"] or 0)), 1):
        row["default_position"] = n
