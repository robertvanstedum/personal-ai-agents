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
# The record holds no pull request title and no request's words, which anyone may have written: numbers, kinds and
# counts only, so a turn that quotes it is not one that read untrusted text. minimoi_work_status reads the words.
KINDS = {"mc_saved": "saved by Master Craftsman", "cos_saved": "saved by Chief of Staff", "mc_proposals": "MC proposal(s)",
         "task_proposals": "task or work card(s)", "notices": "notice(s)", "agent_requests": "agent request(s)",
         "send_cards": "send card(s)", "escalations": "S1/S2"}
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


def _kinds(waiting: list) -> str:
    counts = {}
    for entry in waiting:
        label = KINDS.get(str(entry.get("source")), "other item(s)")        # our words, never the record's
        counts[label] = counts.get(label, 0) + 1
    return ", ".join(f"{n} {label}" for label, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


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
        total = facts.get("waiting_for_owner_total")
        if total is None:
            total = _said_total(work[0], "Waiting for the owner")
        # A source that was not read may hold more: the count is then a floor, never the number.
        unsure = any(u.startswith(("waiting records:", "what is waiting")) for u in unseen)
        waiting_count = _count(len(waiting), total,
                               cut=unsure or (total is None and len(waiting) >= WAITING_KEPT))
        if unsure and not (waiting or total):
            waiting_count = "none found, but not every record was read"
    kinds = since = ""
    if waiting:
        listed = f"of the {len(waiting)} listed, " if str(len(waiting)) != waiting_count else ""
        kinds = listed + _kinds(waiting)
        dates = sorted(str(i.get("since")) for i in waiting if i.get("since"))
        since = f"; oldest listed since {dates[0][:10]}" if dates else ""
        needs.append(f"{waiting_count} item(s) wait for you: {kinds}{since}")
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
            ("open pull requests", "open_pull_requests", facts.get("open_pull_requests_total"),
             any(u.startswith("open pull requests past the") for u in unseen)),
            ("workflow runs not finished", "workflow_runs", facts.get("workflow_runs_total"), False),
            ("open requests between agents", "agent_requests", facts.get("agent_requests_total"), older),
            ("delegated jobs open or lately ended", "delegated_jobs",
             facts.get("delegated_jobs_total") or _said_total(work[0], "Delegated jobs open or lately ended"), False)):
        items = facts.get(key)
        # A list shortened to fit is not the count: without a total of its own it is only a floor.
        short = any(u.startswith(f"all of {key.replace('_', ' ')}:") for u in unseen)
        cut = cut or (short and total is None)
        counts.append(f"{title}: {'not read' if items is None else _count(len(items), total, cut=cut)}")
    # Commit subjects are other people's words: the record keeps counts and states only, never them.
    production = [line for line in str(live[0]).splitlines()
                  if line.strip() and not line.startswith(("Read at ", "Sources: ", "Could not see: ",
                                                           "Commit subjects, written by others", "- commit "))]
    if len(production) > 6:
        production = production[:6] + [f"{len(production) - 6} more lines of the live status not kept"]
    lines = [f"Waiting for the owner: {waiting_count or 'not read'}. In flight: " + "; ".join(counts)]
    lines += production[:2]
    if waiting:
        lines.append(f"Waiting, by kind: {kinds}{since}")
    lines += production[2:]
    numbers = [f"#{p['number']}" for p in (pulls or []) if isinstance(p.get("number"), int)][:SHOWN]
    if numbers:
        lines.append("Newest open pull requests: " + ", ".join(numbers))
    lines.append("Titles and what each request says are not kept here: minimoi_work_status reads them.")
    lines += [f"Not seen: {u}" for u in gaps + [u for u in unseen if u not in gaps]]
    why = "not read: " + "; ".join(gaps or failed) if gaps or failed else ""
    return {"read_at": facts.get("observed_at"), "source": SOURCE, "lines": lines, "needs_owner": needs,
            "own_words": True,
            "urgent": urgent, "complete": not (failed or gaps), "why": why}


def with_threads(part: dict, read) -> dict:
    """The part with what the work threads did and the escalations (specs/mm13-path2.md section 9), after the first line.
    That they could not be read is said, and the part is then not complete."""
    try:
        more = read()
    except Exception as exc:  # noqa: BLE001 - any failure is named, never left out
        why = f"not read: work threads and escalations ({type(exc).__name__})"
        return {**part, "lines": part["lines"] + [why], "complete": False, "why": "; ".join(w for w in (part["why"], why) if w)}
    return {**part, "lines": part["lines"][:1] + more["lines"] + part["lines"][1:], "urgent": more["urgent"] + part["urgent"]}


def threads() -> dict:
    try:
        from minimoi_portal.guild_ui import escalations
    except ImportError:                                  # a portal older than this file still answers
        return {"lines": [], "urgent": []}
    return escalations.morning()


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
    print(json.dumps(with_threads(shape(readings.work_status(), readings.live_status()), threads), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
