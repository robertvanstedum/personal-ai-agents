"""The "in flight and waiting" part of the morning record: block 3's own readings, taken inside the portal.

gather.py pipes this file to ``docker exec -i minimoi-portal python -`` so the reading is made with the portal's code,
its read-only GitHub reader and its records, with no model and no partner turn. It prints one JSON line:
{"read_at", "source", "lines", "needs_owner", "complete"}. Nothing here reads anything of its own: what is read, and
what could not be, is block 3's answer (core/mc_tools/readings.py).
"""
from __future__ import annotations

import json
import os
import re
import sys

SOURCE = "block 3's live-status and work-status readings, taken in the staging portal"
APP = "/app"
SHOWN = 3
WAITING_KEPT = 24            # block 3 hands over no more of the waiting list than this
# Block 3 names what it could not see. Some of that is true of every reading (another machine's unpushed work, the
# Build Log); these starts are records that should have been read, so the part is only partly read.
GAPS = ("waiting records:", "delegated jobs", "what is waiting", "requests between agents")


def _said_total(words, title: str):
    """The total block 3 states in its words, where its facts hold only the first part of a list."""
    found = re.search(rf"^{re.escape(title)}: (\d+)", str(words), re.M)
    return int(found.group(1)) if found else None


def _count(kept: int, total=None, *, cut: bool = False) -> str:
    """How many there are: the stated total, or "at least N" where only that much is known."""
    number = max(kept, total or 0)
    return f"at least {number}" if cut else str(number)


def shape(work: tuple, live: tuple) -> dict:
    """``work`` and ``live`` are the readings' (words, facts). What waits on the owner comes first, so a long list of
    pull requests can never push it out of the record."""
    facts = work[1]
    failed = [str(s.get("source")) for _w, f in (work, live) for s in f.get("sources", [])
              if str(s.get("state", "")).startswith("failed")]
    unseen = [str(u) for _w, f in (work, live) for u in f.get("could_not_see", [])]
    gaps = [u for u in unseen if u.startswith(GAPS)]
    waiting = facts.get("waiting_for_owner")
    needs, urgent, waiting_count = [], [], ""
    if waiting is not None:
        total = _said_total(work[0], "Waiting for the owner")
        # A source that was not read may hold more: the count is then a floor, never the number.
        unsure = any(u.startswith(("waiting records:", "what is waiting")) for u in unseen)
        waiting_count = _count(len(waiting), total,
                               cut=unsure or (total is None and len(waiting) >= WAITING_KEPT))
        if unsure and not (waiting or total):
            waiting_count = "none found, but not every record was read"
    if waiting:
        first = waiting[0]
        needs.append(f"{waiting_count} item(s) wait for you; oldest: {first.get('kind')} “{first.get('words')}” "
                     f"(act: {first.get('where')})")
    newer = (live[1].get("production") or {}).get("newer_runs") or []
    ended = next((run for run in newer if run.get("status") == "completed"), None)
    if ended:
        at = f" at {', '.join(ended['failed_at'])}" if ended.get("failed_at") else ""
        again = "; a newer run is still going" if any(run.get("status") != "completed" for run in newer) else ""
        urgent.append(f"A production deploy run finished as {ended.get('conclusion')}{at}: production may be partly "
                      f"updated{again}")
    # The turn gets only a few lines of each part (core/morning/record.words), so the order is the point: how much waits,
    # how much is in flight and what production runs come before any list of items.
    pulls = facts.get("open_pull_requests")
    older = any(u.startswith(("requests older than", "requests between agents:")) for u in unseen)
    counts = []
    for title, key, total, cut in (
            ("open pull requests", "open_pull_requests", None,
             any(u.startswith("open pull requests past the") for u in unseen)),
            ("workflow runs not finished", "workflow_runs", facts.get("workflow_runs_total"), False),
            ("open requests between agents", "agent_requests", facts.get("agent_requests_total"), older),
            ("delegated jobs open or lately ended", "delegated_jobs",
             _said_total(work[0], "Delegated jobs open or lately ended"), False)):
        items = facts.get(key)
        counts.append(f"{title}: {'not read' if items is None else _count(len(items), total, cut=cut)}")
    production = [line for line in str(live[0]).splitlines()
                  if line.strip() and not line.startswith(("Read at ", "Sources: ", "Could not see: "))]
    if len(production) > 6:
        production = production[:6] + [f"{len(production) - 6} more lines of the live status not kept"]
    lines = [f"Waiting for the owner: {waiting_count or 'not read'}. In flight: " + "; ".join(counts)]
    lines += production[:2]
    lines += [f"- {i.get('kind')} “{i.get('words')}” since {i.get('since') or 'unknown'}"
              for i in (waiting or [])[:SHOWN]]
    if waiting and len(waiting) > SHOWN:
        lines.append(f"- {waiting_count} in all, {SHOWN} shown")
    lines += production[2:]
    lines += [f"Pull request #{p.get('number')} “{p.get('title')}”" for p in (pulls or [])[:3]]
    lines += [f"Not seen: {u}" for u in gaps + [u for u in unseen if u not in gaps]]
    why = "not read: " + "; ".join(gaps or failed) if gaps or failed else ""
    return {"read_at": facts.get("observed_at"), "source": SOURCE, "lines": lines, "needs_owner": needs,
            "urgent": urgent, "complete": not (failed or gaps), "why": why}


def main() -> int:
    sys.path.insert(0, APP)
    from minimoi_portal.guild_ui import mc_tools_wiring as wiring
    env = dict(os.environ)
    cfg = wiring.settings(env)
    if cfg is None:
        print(json.dumps({"error": "mc_tools_off"}))
        return 0
    from minimoi_portal.guild_ui import owner_waiting
    # The notices live in the portal's own process; this one reads what that process saved.
    use_saved = getattr(owner_waiting, "use_saved_notices", None)     # a portal older than this file still answers
    if use_saved:
        use_saved(env)
    queue = env.get("GUILD_QUEUE_PATH") or "/app/runtime/guild/build_queue.json"
    readings = wiring.readings_for(env, cfg, base_url=env.get("BASE_URL", ""),
                                   ledger_root=os.path.join(os.path.dirname(queue), "agent_requests"))
    print(json.dumps(shape(readings.work_status(), readings.live_status()), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
