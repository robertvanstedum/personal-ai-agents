"""Compare reviewed periods and check isolation inventories. See specs/partner-work-review-p2.md."""
from collections import Counter
from datetime import date
import json

from . import effort
from .returns import _hash, _object, _token
from .work_review import permitted, require


def _period(days):
    mix = Counter()
    for day in days:
        mix.update(day["mix"])
    outcomes = {k: {n: sum(d["outcomes"][k][n] for d in days) for n in ("yes", "unknown")}
                for k in effort.MEASURES}
    count = sum(d["decisions"] for d in days)
    interventions = sum(d["help"] for d in days)
    covered = all(d["coverage"] == "complete" for d in days)
    covered &= (date.fromisoformat(days[-1]["day"]) - date.fromisoformat(days[0]["day"])).days == len(days)-1
    return dict(start=days[0]["day"], end=days[-1]["day"], decisions=count, help=interventions,
                coverage="complete" if covered else "partial", outcomes=outcomes, mix=dict(mix),
                per_100=round(100 * interventions / count, 2) if covered and count else None)


def compare(raw):
    """Compare equal periods of permitted work. Refuse uneven windows and avoid causal conclusions."""
    packet = json.loads(raw, object_pairs_hook=_object)
    require(permitted(packet))
    for day in packet["days"]:
        require(permitted(day) and all(permitted(e) for e in day["events"]))
    data, _ = effort.review(raw)
    days = data["days"]
    # One admitted series prevents overlap and duplicate events across window boundaries.
    n = len(days)
    require(n >= 2 and n % 2 == 0)
    contiguous = (date.fromisoformat(days[-1]["day"]) - date.fromisoformat(days[0]["day"])).days == n-1
    first, last = _period(days[:n//2]), _period(days[n//2:])
    finding = effort._compare(first, last) if contiguous else "missing days"
    if any(d["outcomes"]["unintended_write"]["yes"] for d in days):
        finding = "investigate unintended write"
    data.update(before=first, after=last, comparison=finding)
    lines = ["# Comparable periods", "", finding, ""]
    for p in (first, last):
        rate = p["per_100"] if p["per_100"] is not None else "unknown"
        lines += [f"**{p['start']} through {p['end']}** · {p['coverage']}",
                  f"{p['help']} interventions for {p['decisions']} decisions · {rate} per 100."]
        lines += [f"- {key.replace('_', ' ')} · {v['yes']} yes, {v['unknown']} unknown"
                  for key, v in p["outcomes"].items()]
        lines.append("")
    lines.append("These counts cannot establish a cause or confer authority.")
    return data, "\n".join(lines)+"\n"


def isolation(raw):
    """Compare complete staging inventories. This cannot verify live access or create a grant."""
    packet = json.loads(raw, object_pairs_hook=_object)
    require(permitted(packet) and packet["schema"] == "recovery-inventory/1" and packet["environment"] == "staging")
    source, target, restored = [packet[k] for k in ("source", "target", "restored")]
    for inventory in (source, target, restored):
        require(permitted(inventory) and inventory["complete"] is True)
        _token(inventory["installation"])
    require(source["installation"] != target["installation"] == restored["installation"])
    counts = {}
    for key in ("records", "permissions"):
        sets = []
        for inventory in (source, target, restored):
            values = inventory[key]
            require(isinstance(values, list))
            keys = {_hash(v) for v in values}
            require(len(keys) == len(values))
            sets.append(keys)
        prior, expected, actual = sets
        if key == "records":
            require(prior and expected)
        counts[key] = dict(expected=len(expected), recovered=len(actual), missing=len(expected-actual),
                           unexpected=len(actual-expected), shared=len(prior & (expected | actual)))
    issue = any(c[k] for c in counts.values() for k in ("missing", "unexpected", "shared"))
    state = "investigate" if issue else "supplied inventories agree"
    if not issue and not source["permissions"]:
        state = "source permission isolation untested"
    elif not issue and not target["permissions"]:
        state = "target permission recovery untested"
    report = ["# Recovery and installation separation", "", state, ""]
    for key, row in counts.items():
        report.append(f"- {key.title()} · " + ", ".join(f"{k} {v}" for k, v in row.items()))
    report += ["", "This compares selected inventories. It cannot prove live denial of access or grant a permission."]
    return dict(state=state, counts=counts, authority="none"), "\n".join(report)+"\n"
