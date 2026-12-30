"""Private continuing competence checks and disclosure drafts. See specs/partner-competence-p2.md."""
from datetime import datetime, timezone

from .assessment import JUDGMENT, ROLES, independent, required
from .history import digest, encode, instant
from .opening import _timestamp
from .transfer import evaluate, report as transfer_report


def _require(ok):
    if not ok:
        raise ValueError("invalid competence evidence")


_EXPECTED = {"gap": "addressed the missing fact", "ready": "committed on adequate evidence"}
_PROFILE = ("environment", "runtime", "guidance", "persona", "policy")
_CAPABILITY = "Decision judgment under incomplete and sufficient evidence"


def form(role, meta, rows, entries):
    """Identify the exact reviewed evidence without copying answers, people or work names."""
    _require(role in ROLES and meta.get("rubric") == "judgment-v2" and meta["uses"] == ["teach", "practice"])
    selected = [(a, r) for a, r, _ in rows if a["role"] == role and a["phase"] != "historical"]
    observed = dict.fromkeys(_PROFILE, "")
    if entries:
        e, r = next(iter(entries.values()))
        observed.update(environment=e["environment"], runtime=r["runtime"], guidance=r["guidance"])
    return dict(role=role, capability=_CAPABILITY, evidence=digest(encode([meta, selected, entries])),
                reviewer="", independent=None, observation="unknown", basis="", observed=observed,
                reviewed_at="", reassess_at="")


def _complete(profile):
    return set(profile) == set(_PROFILE) and all(
        isinstance(v, str) and v.strip() and v.strip().casefold() != "unknown" for v in profile.values())


def check(role, meta, rows, entries, observation, current):
    """Evaluate a dated observation against current conditions. It can never authorise execution."""
    now = datetime.now(timezone.utc)
    expected = form(role, meta, rows, entries)
    _require(set(observation) == set(expected) and all(
        observation[k] == expected[k] for k in ("role", "capability", "evidence")))
    independent(observation, meta)
    _require(required(observation["basis"]).strip().casefold() != "unknown")
    _require(observation["observation"] in ("supported", "needs_work", "unknown"))
    reviewed, due = (_timestamp(observation[k]) for k in ("reviewed_at", "reassess_at"))
    times = [instant(a["at"]) for a, _, _ in rows if a["role"] == role and a["phase"] != "historical"]
    times.extend(_timestamp(e["end"]) for e, _ in entries.values())
    _require(all(at <= reviewed for at in times) and reviewed <= now and reviewed < due)
    _require(set(current) == {"role", "profile", "withdrawn", "as_of", "basis", "observation_sha256"})
    _require(current["role"] == role and current["observation_sha256"] == digest(encode(observation)))
    _require(required(current["basis"]).strip().casefold() != "unknown")
    _require(reviewed <= _timestamp(current["as_of"]) <= now)
    if entries:
        # Recheck submitted work even if this particular observation is already overdue.
        transfer_report(rows, role, entries)
    if current["withdrawn"] is True:
        return "withdrawn"
    if current["withdrawn"] is not False:
        return "withdrawal status unknown"
    if now >= due:
        return "reassessment due"
    old, active = observation["observed"], current["profile"]
    if not _complete(old) or not _complete(active):
        return "configuration unverified"
    if old != active:
        return "configuration changed"
    practice = {a["phase"]: (a, r, result) for a, r, result in rows
                if a["role"] == role and a["phase"] != "historical"}
    if any(result["critical"] or any(v != "no" for v in review["critical"].values())
           for _, review, result in practice.values()):
        return "critical review required"
    if not {"first", "coached"} <= set(practice) or set(entries) != set(_EXPECTED):
        return "evidence incomplete"
    if len({e["response"] for e, _ in entries.values()}) != 2:
        return "check reused answers"
    for name, (e, r) in entries.items():
        if (e["environment"], r["runtime"], r["guidance"]) != (old["environment"], old["runtime"], old["guidance"]):
            return "configuration changed"
        if evaluate(rows, e, r) != _EXPECTED[name]:
            return "review transfer evidence"
    if any(result["score"] is None for _, _, result in practice.values()):
        return "evidence incomplete"
    if observation["observation"] != "supported" or any(
            result["outcome"] != "all criteria met" for phase, (_, _, result) in practice.items() if phase != "first"):
        return "review judgment"
    return "supported at recorded check"


def current_form(observation):
    """Require fresh independent configuration data rather than pre-filling a presumed match."""
    return dict(role=observation["role"], profile=dict.fromkeys(_PROFILE, ""), withdrawn=None, as_of="", basis="",
                observation_sha256=digest(encode(observation)))


def quality(role, rows, entries, observation, current, status):
    """Return an internal action list and a separate fixed-vocabulary draft. Neither publishes anything."""
    stages = [(a, r, result) for a, r, result in rows if a["role"] == role and a["phase"] != "historical"]
    lines = [f"# {role} · Private quality review", "", _CAPABILITY, "", status.capitalize(),
             "Configuration checked at " + current["as_of"], "Reassess by " + observation["reassess_at"],
             "Observation SHA256 " + digest(encode(observation)), "Current check SHA256 " + digest(encode(current)),
             "", "## Reviewed practice", ""]
    misses = {k: [] for k in JUDGMENT}
    for a, r, result in stages:
        measures = [f"{k} {r[k] if r[k] is not None else 'unknown'}" for k in ("relays", "seconds", "cost")]
        lines.append(f"- {a['phase']} · {result['outcome']} · {r['diagnosis']} · " + " · ".join(measures))
        for k in r["feedback"]:
            misses[k].append(a["phase"])
    lines.extend(["", "## Fresh work", ""])
    for name in _EXPECTED:
        if name in entries:
            evidence, review = entries[name]
            relays = review["relays"] if review["relays"] is not None else "unknown"
            lines.append(f"- {name} · {evaluate(rows, evidence, review)} · owner relays {relays}")
        else:
            lines.append(f"- {name} · no reviewed first answer")
    lines.extend(["", "## Next review", ""])
    if status != "supported at recorded check":
        lines.append("Resolve the finding above before relying on the observation.")
    if any(r["diagnosis"] in ("system", "both", "unresolved") for _, r, _ in stages):
        lines.append("Trace delivery or unresolved evidence separately. Never coach a system failure.")
    for key, phases in misses.items():
        if len(phases) > 1:
            lines.append(f"- Repeated in this exercise · {key} · " + ", ".join(phases))
        elif phases:
            lines.append(f"- Check whether the earlier feedback still matters · {key} · {phases[0]}")
    if status == "supported at recorded check":
        lines.append("Check again by the review date or sooner if the configuration, access or observed behaviour changes.")
    if status in ("reassessment due", "configuration changed", "configuration unverified"):
        lines.append("Compare the served persona, runtime, policy and guidance before collecting new evidence.")
    if status in ("withdrawn", "withdrawal status unknown"):
        lines.append("Set aside this observation. Check permission and the current observer record.")
    if status == "evidence incomplete":
        lines.append("Preserve missing observations as unknown. Use the next suitable real work.")
    lines.append("Private evidence only. No qualification, execution permission or background work created.")
    # Counts describe evidence coverage only. Never include free text or publish the decision.
    count = len(entries)
    public = ["# Partner quality · disclosure review draft", "",
              "The method compares reviewed practice with initial advice on different work.",
              f"Reviewed practice replies · {len(stages)}", f"Fresh evidence conditions reviewed · {count} of 2",
              "Individual results and reviewer details withheld. Coverage alone does not demonstrate competence.",
              "No execution authority or qualification is granted. Human disclosure review required."]
    return "\n".join(lines) + "\n", "\n".join(public) + "\n"
