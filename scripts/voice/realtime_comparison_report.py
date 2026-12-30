#!/usr/bin/env python3
"""Print what the language pages measured, per language, kind, provider and exact model, with the counts behind it.

Serves specs/realtime-model-switching-2026-12-30.md. Reads the JSON lines core/realtime_voice/measurements.py keeps; give
it files or realtime_measurements folders. Prints only: it writes no file, calls no provider, and ranks nothing.

    python scripts/voice/realtime_comparison_report.py <folder or file> [...] [--language german] [--kind comparison]
        [--since 2026-12-30]
"""
import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

MEANING = """\
What the response time is: from the learner's last voiced sample at the microphone to the tutor's first audible sample
in the browser. It is a playback estimate: the way from the output to the ear (Bluetooth above all) is not in it.
Both providers are set to wait for 1200 ms of silence before they answer. The learner waits through that too, so it is
part of the number: it is neither subtracted nor listed apart, and a value near 1.2 s is the fastest there can be.
A turn that could not be measured is counted under its reason and has no time. Few turns, different scenes, devices or
networks make two models hard to compare: read the counts and conditions before the times."""
P95_FROM = 20


def rank(values, share):
    """The nearest-rank percentile: a value that was really measured."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def middle(values):
    ordered, half = sorted(values), len(values) // 2
    return ordered[half] if len(ordered) % 2 else (ordered[half - 1] + ordered[half]) / 2


def sec(ms):
    return f"{ms / 1000:.2f} s"


def read(paths):
    """(records, number of lines that are not a record)."""
    rows, bad = [], 0
    for path in paths:
        for file in sorted(path.glob("*.jsonl")) if path.is_dir() else [path]:
            for line in file.read_text(encoding="utf-8").splitlines():
                try:
                    row = json.loads(line)
                    if row["type"] not in ("segment", "rating"):
                        raise ValueError
                    rows.append(row)
                except (ValueError, KeyError, TypeError):
                    bad += 1
    return rows, bad


def typical(name, values):
    values = [v for v in values if v is not None]
    return f"{name}: median {sec(middle(values))} ({len(values)})" if values else f"{name}: not measured"


def group_lines(calls, ratings):
    waits = [w for c in calls for w in c["waits_ms"]]
    turns, flow = Counter(), Counter()
    for c in calls:
        turns.update(c["turns"])
        flow.update(c["flow"])
    lines = [f"  {sum(c['connected'] for c in calls)} of {len(calls)} calls connected"]
    if waits:
        tail = f", p95 {sec(rank(waits, .95))}" if len(waits) >= P95_FROM else ""
        lines.append(f"  response: median {sec(middle(waits))}, p90 {sec(rank(waits, .9))}{tail}, {len(waits)} turns")
    else:
        lines.append("  response: no response time was measured")
    missed = [(name.replace("_", " "), n) for name, n in turns.items() if n and name != "valid"]
    lines.append(f"  not measured: {sum(n for _, n in missed)}"
                 + (f" ({', '.join(f'{name} {n}' for name, n in missed)})" if missed else ""))
    lines.append("  " + "; ".join(typical(label, [c["startup"][key] for c in calls if c["connected"]]) for label, key in (
        ("start to connected", "connected_ms"), ("start to first sound", "first_audio_ms"))))
    lines.append("  " + typical("switch", [c["switch_ms"] for c in calls]))
    # Every turn counts here except the ones the learner took back or the end of the call cut off.
    answered = sum(turns.values()) - turns["superseded"] - turns["unfinished"]
    lines.append("  flow: " + ", ".join(f"{name.replace('_', ' ')} {n}" for name, n in flow.items())
                 + f", no response {turns['no_response']}, of {answered} turns")
    lines.append("  " + typical("tutor stops when interrupted", [ms for c in calls for ms in c["barge_in_stop_ms"]]))
    scores = []
    for name in ("naturalness", "delay"):
        given = [r[name] for r in ratings if r[name] is not None]
        scores.append(f"{name} {sum(given) / len(given):.1f} ({len(given)})" if given else f"{name} none")
    lines.append("  ratings, 1 to 5: " + ", ".join(scores))
    seen = lambda key: ", ".join(f"{value} {n}" for value, n in Counter(c[key] or "unknown" for c in calls).most_common())
    lines.append(f"  conditions (calls): {seen('device')} · {seen('browser')} · scene {seen('scene')} · tutor {seen('persona')}"
                 f" · voice {seen('voice')} · read by {seen('method')} · served as {seen('served_model')} · build {seen('build')}")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path)
    parser.add_argument("--language", choices=("german", "portuguese"))
    parser.add_argument("--kind", choices=("comparison", "lesson"))
    parser.add_argument("--since", default="", help="first day, as YYYY-MM-DD")
    args = parser.parse_args(argv)
    missing = [str(p) for p in args.paths if not p.exists()]
    if missing:
        print("not found: " + ", ".join(missing), file=sys.stderr)
        return 2
    rows, bad = read(args.paths)
    groups = {}
    for row in rows:
        if (args.language and row["language"] != args.language) or (args.kind and row["kind"] != args.kind) or row["received_at"][:10] < args.since:
            continue
        key = (row["language"], row["kind"], row["provider"], row["requested_model"])
        groups.setdefault(key, {"segment": [], "rating": []})[row["type"]].append(row)
    print("Realtime voice, as measured in the browser\n\n" + MEANING + "\n")
    if bad:
        print(f"{bad} line{'s' if bad > 1 else ''} could not be read.\n")
    measured = {key: group for key, group in groups.items() if group["segment"]}
    if not measured:
        print("No measured call in these files for this selection.")
    for key, group in sorted(measured.items()):
        print("\n".join([" · ".join(key), *group_lines(group["segment"], group["rating"])]) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
