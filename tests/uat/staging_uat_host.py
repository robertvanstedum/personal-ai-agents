#!/usr/bin/env python3
"""The host's half of the staging UAT's 1.3 cases (specs/mm13-certification-1223.md, cases E5 and E7) and of its work
thread cases (specs/mm13-path2.md section 11, cases T1, T2, T4 and T5).

A page cannot show when a tool call was admitted or whether it was refused, so this reads the platform's own record of
the turns one finished run made: which run was bound to the turn and when, each tool call's admission and outcome, the
refusals in the run's time window, and whether anything wrote a spend record in it. For the T cases it also reads whether
Master Craftsman's own ask counts toward the thread's hourly limit, and the lines staging wrote in place of phone messages.

Runs on the staging host as root, after run_staging_uat.sh. It reads only: SELECT statements through the database
container, and file times through the partners' containers. It prints JSON, and never a setting's value or a token.

    python3 tests/uat/staging_uat_host.py /opt/minimoi-staging/uat/<run id>

Exit code: 0 when every check of the cases that ran holds, 1 when one does not, 2 when the run cannot be read.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import staging_uat as uat  # noqa: E402

DB = ["docker", "exec", "-i", "postgres-ai-agents", "psql", "-U", "postgres", "-d", "personal_agents", "-At"]
STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00")
CONVERSATION = re.compile(r"[A-Za-z0-9_-]{1,80}")
SPEND_CONTAINERS = ("minimoi-portal", "minimoi-cos-scheduler")

TURNS = """SELECT coalesce(json_agg(x ORDER BY x.id), '[]') FROM (
  SELECT l.id, l.conversation_id, l.state, extract(epoch FROM l.created_at)::float8 AS started,
    extract(epoch FROM l.updated_at)::float8 AS ended, extract(epoch FROM t.run_bound_at)::float8 AS run_bound,
    (SELECT coalesce(json_agg(json_build_object('tool', a.tool, 'status', a.result_status, 'code', a.result_code,
        'admitted', extract(epoch FROM a.admitted_at)::float8, 'finished', extract(epoch FROM a.finished_at)::float8)
        ORDER BY a.admitted_at), '[]') FROM guild.mc_tool_admissions a
      WHERE a.ledger_id = l.id AND a.claim_generation = l.claim_generation) AS admissions
  FROM guild.mc_turn_ledger l LEFT JOIN guild.mc_tool_turns t
    ON t.ledger_id = l.id AND t.claim_generation = l.claim_generation
  WHERE l.conversation_id IN ({ids})) x"""
REFUSALS = """SELECT coalesce(json_agg(json_build_object('tool', r.tool, 'code', r.code, 'at', r.recorded_at,
    'conversation_id', l.conversation_id)), '[]') FROM guild.mc_tool_refusals r
  LEFT JOIN guild.mc_turn_ledger l ON l.id = r.ledger_id WHERE r.recorded_at BETWEEN '{a}' AND '{b}'"""

# The count the database holds against the limit (cap_after, threads_step10.sql) at the moment of one ask of the lead's.
COUNTED = """SELECT json_build_object('messages', count(*), 'has_this_ask', coalesce(bool_or(m.no = {no}), false))
  FROM work_threads.work w JOIN work_threads.message a ON a.installation = w.installation AND a.work_id = w.id AND a.no = {no}
  JOIN work_threads.message m ON m.installation = w.installation AND m.work_id = w.id AND m.author = 'mc'
    AND m.kind IN ('note', 'ask', 'answer', 'proposal') AND m.no > w.cap_from AND m.no <= a.no AND m.at > a.at - interval '1 hour'
  WHERE w.short_ref = '{ref}'"""
THREAD_REF = re.compile(r"T-[0-9a-f]{8}")
# The one shape a phone message may have (core/escalations.py, phone): fixed words, the thread and the number.
PHONE_LINE = "S2 · work stopped on {ref}: An item is held and blocks the rest. Answer in MiniMoi (E-{no})."
THREAD_TOOLS = {"T1": "minimoi_work_threads", "T2": "minimoi_thread_ask", "T4": "minimoi_thread_ask", "T5": "minimoi_escalate"}


def sql(statement: str):
    out = subprocess.run([*DB, "-v", "ON_ERROR_STOP=1", "-c", "SET default_transaction_read_only = on", "-c", statement],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise RuntimeError(out.stderr.strip()[:300])
    return json.loads(out.stdout.split("\n", 1)[1])                 # the first line is the answer to SET


def spend_writes(container: str, started: str) -> dict:
    """How many spend files changed since ``started``, and whether the spend step is switched on. Counts and a yes or
    no only."""
    script = ('[ -n "$MINIMOI_TURN_SPEND_ROOT" ] || { echo "none - "; exit 0; }; '
              f'n=$(find "$MINIMOI_TURN_SPEND_ROOT" -type f -newermt "{started}" | wc -l); '
              'on=no; [ "$MINIMOI_TURN_SPEND" = 1 ] && on=yes; echo "$n $on"')
    out = subprocess.run(["docker", "exec", container, "sh", "-c", script], capture_output=True, text=True, timeout=60)
    files, on = (out.stdout.split() + ["?", "?"])[:2]
    return {"files_changed": files, "switched_on": on}


def phone_lines() -> dict:
    """Where the portal's messages to the owner go, and the texts staging wrote to its test file instead of a phone."""
    script = ("import json, os\nfrom core import owner_telegram as o\ns = o.from_environ(partner='mc')\n"
              "rows = [json.loads(x)['text'] for x in open(s.path, encoding='utf-8')] if os.path.exists(s.path) else []\n"
              "print(json.dumps({'mode': s.mode, 'texts': rows}))")
    out = subprocess.run(["docker", "exec", "minimoi-portal", "python3", "-c", script], capture_output=True, text=True, timeout=60)
    return json.loads(out.stdout) if out.returncode == 0 else {"mode": "unknown", "texts": []}


def thread_checks(ran: dict, turns: list[dict], evidence: dict, counted: dict | None, phone: dict | None) -> dict:
    """Pure: the host's verdicts for the T cases that ran. ``evidence`` maps a case id to what the page's half kept."""
    out = {}
    for case, tool in THREAD_TOOLS.items():
        if case in ran:
            calls = [a for t in turns if t["conversation_id"] == ran[case] for a in t.get("admissions") or () if a["tool"] == tool]
            out[f"{case} {tool} recorded as done"] = {"ok": any(a["status"] == "done" for a in calls),
                                                     "calls": [{k: a.get(k) for k in ("status", "code")} for a in calls]}
    if "T2" in ran and evidence["T2"].get("ask"):
        got = counted or {}
        out["T2 the ask counts toward the twenty messages an hour"] = {
            "ok": got.get("has_this_ask") is True and got.get("messages", 99) <= 20, **got}
    if "T5" in ran and evidence["T5"].get("no"):
        ev = evidence["T5"]
        mine = [x for x in (phone or {}).get("texts") or () if f"(E-{ev['no']})" in x]
        out["T5 one line in the fixed form, to the test file"] = {
            "ok": mine == [PHONE_LINE.format(ref=ev["thread"], no=ev["no"])] and phone["mode"] == "file", "lines": mine,
            "mode": (phone or {}).get("mode")}
    return out


def relay_lines(started: str, finished: str) -> list[dict]:
    out = subprocess.run(["docker", "logs", "--since", started, "--until", finished, "minimoi-mc-relay"],
                         capture_output=True, text=True, timeout=60)
    rows = []
    for line in out.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict) and row.get("event") == "stream":
            rows.append(row)
    return rows


def relay_end(turn: dict, lines: list[dict]) -> dict | None:
    """Pure: the relay's own line for one ledger turn. The two share no id, so it is the line whose end is nearest the
    turn's, within 5 seconds. ``recovered`` true means the runtime ended the stream in its append-only error and the
    recorded answer was kept."""
    near = [(abs((uat._epoch(r["at"]) or 0) - (turn["ended"] or 0)), r) for r in lines]
    gap, row = min(near, key=lambda x: x[0], default=(99, None))
    return {k: row.get(k) for k in ("at", "outcome", "recovered", "failure", "ms")} if row and gap <= 5 else None


def checks(ran: dict, turns: list[dict], refusals: list[dict], spend: dict) -> dict:
    """Pure: the verdict of each host check from what was read. ``ran`` maps a case id to its conversation id."""
    out = {}
    last = lambda cid: next((t for t in reversed(turns) if t["conversation_id"] == cid), None)
    if "E5" in ran:
        row = last(ran["E5"])
        out["E5 bound and admitted before the reply ended"] = uat.match_tool_turn(row) if row else {
            "ok": False, "problems": ["the turn is not in the ledger"]}
    if "E7" in ran:
        row = last(ran["E7"])
        out["E7 shared lookup recorded as done"] = uat.match_admission(row, "minimoi_shared_lookup") if row else {
            "ok": False, "problems": ["the turn is not in the ledger"]}
    with_tools = [t for t in turns if t.get("admissions")]
    late = {str(t["id"]): m["problems"] for t in with_tools if not (m := uat.match_tool_turn(t))["ok"]}
    out["every tool turn of the run bound early"] = {"ok": not late, "tool_turns": len(with_tools), "problems": late}
    unbound = [r for r in refusals if r["code"] == "tool_run_not_bound"]
    out["no tool_run_not_bound refusal in the run's window"] = {"ok": not unbound, "seen": unbound}
    wrote = {c: v for c, v in spend.items() if v["files_changed"] not in ("0", "none")}
    out["no spend record written in the run's window"] = {"ok": not wrote, "containers": spend}
    return out


def main(argv: list[str]) -> int:
    try:
        report = json.loads((Path(argv[0]) / "report.json").read_text("utf-8"))
        a, b = report["started"], report["finished"]
        if not (STAMP.fullmatch(a) and STAMP.fullmatch(b)):
            raise ValueError("the run's times are not in the expected form")
    except (IndexError, OSError, KeyError, ValueError) as e:
        print(f"error: cannot read the run: {e}", file=sys.stderr)
        return 2
    ran, ids = {}, set()
    for r in report["results"]:
        cid = str(r["evidence"].get("conversation_id") or "")
        if CONVERSATION.fullmatch(cid):
            ran[r["id"]] = cid
            ids.add(cid)
    turns = sql(TURNS.format(ids=", ".join(f"'{i}'" for i in sorted(ids)))) if ids else []
    refusals = sql(REFUSALS.format(a=a, b=b))
    found = checks(ran, turns, refusals, {c: spend_writes(c, a) for c in SPEND_CONTAINERS})
    evidence = {r["id"]: r["evidence"] for r in report["results"]}
    asked = (evidence.get("T2") or {}).get("ask") or {}
    ref = str((evidence.get("T2") or {}).get("thread") or "")
    counted = sql(COUNTED.format(no=asked["no"], ref=ref)) if type(asked.get("no")) is int and THREAD_REF.fullmatch(ref) else None
    found.update(thread_checks(ran, turns, evidence, counted, phone_lines() if "T5" in ran else None))
    lines = relay_lines(a, b)
    by_chat = {c: k for k, c in ran.items()}
    relay = [{"case": by_chat.get(t["conversation_id"]), "ledger_id": t["id"], "state": t["state"], "relay": relay_end(t, lines)}
             for t in turns]
    print(json.dumps({"relay": relay, "run_id": report["run_id"], "started": a, "finished": b, "checks": found, "turns": turns,
                      "refusals": refusals}, indent=1, ensure_ascii=False))
    return 0 if all(c["ok"] for c in found.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
