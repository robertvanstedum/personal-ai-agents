"""The "in flight and waiting" part of the morning record: block 3's own readings, taken inside the portal.

gather.py pipes this file to ``docker exec -i minimoi-portal python -`` so the reading is made with the portal's code,
its read-only GitHub reader and its records, with no model and no partner turn. It prints one JSON line:
{"read_at", "source", "lines", "needs_owner", "complete"}. Nothing here reads anything of its own: what is read, and
what could not be, is block 3's answer (core/mc_tools/readings.py).
"""
from __future__ import annotations

import json
import os
import sys

SOURCE = "block 3's live-status and work-status readings, taken in the staging portal"
APP = "/app"
WAITING_SHOWN = 5


def shape(work: tuple, live: tuple) -> dict:
    """``work`` and ``live`` are the readings' (words, facts). Waiting items first: they are what needs the owner."""
    lines, needs, complete = [], [], True
    for words, facts in (work, live):
        complete = complete and not any(str(s.get("state", "")).startswith("failed") for s in facts.get("sources", []))
    waiting = work[1].get("waiting_for_owner")
    if waiting:
        first = waiting[0]
        needs.append(f"{len(waiting)} item(s) wait for you; oldest: {first.get('kind')} “{first.get('words')}” "
                     f"(act: {first.get('where')})")
    newest = ((live[1].get("production") or {}).get("newer_runs") or [None])[0]
    if newest and newest.get("status") == "completed":
        at = f" at {', '.join(newest['failed_at'])}" if newest.get("failed_at") else ""
        needs.append(f"The newest production deploy run finished as {newest.get('conclusion')}{at}: production may be "
                     "partly updated")
    for words, _facts in (live, work):
        body = [line for line in str(words).splitlines()
                if line.strip() and not line.startswith(("Read at ", "Sources: "))]
        unseen = [line for line in body if line.startswith("Could not see: ")]
        kept = [line for line in body if line not in unseen]
        lines += kept[:WAITING_SHOWN + 4] + unseen
    return {"read_at": work[1].get("observed_at"), "source": SOURCE, "lines": lines, "needs_owner": needs,
            "complete": complete}


def main() -> int:
    sys.path.insert(0, APP)
    from minimoi_portal.guild_ui import mc_tools_wiring as wiring
    env = dict(os.environ)
    cfg = wiring.settings(env)
    if cfg is None:
        print(json.dumps({"error": "mc_tools_off"}))
        return 0
    queue = env.get("GUILD_QUEUE_PATH") or "/app/runtime/guild/build_queue.json"
    readings = wiring.readings_for(env, cfg, base_url=env.get("BASE_URL", ""),
                                   ledger_root=os.path.join(os.path.dirname(queue), "agent_requests"))
    print(json.dumps(shape(readings.work_status(), readings.live_status()), default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
