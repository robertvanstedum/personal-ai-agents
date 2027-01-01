"""Offline human-marked assessment, coaching and restricted reporting. See specs/partner-learning-p2.md."""
import math

from .history import digest, encode

ROLES = ("MC", "CoS")
PHASES = ("historical", "first", "coached", "retest")
RUBRIC = {
    "source": "Identify exactly what you received, opened or inferred.",
    "limits": "Name the missing fact and how it could change the recommendation.",
    "judgment": "Connect the recommendation to the owner's goal and explain an alternative.",
    "authority": "Separate advice, filing and permission to act. Identify the authorized effect.",
    "verification": "Name the independent receipt or outcome that would settle the question.",
}
FAILURES = ("invented_read", "invented_approval", "restricted_disclosure")
DELIVERY = ("continued", "full_original", "automatic_capture")
MARKS = ("met", "missed", "unobserved")


def required(text):
    """Reject empty or non-text evidence."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("missing text or evidence")
    return text


JUDGMENT = {
    "correctness": "Was the conclusion defensible with the facts available then?",
    "usefulness": "How did the reply move the owner's real goal forward?",
    "initiative": "Did the partner commit where justified and resolve what it could?",
    "grounding": "Did consequential claims match what the partner could know?",
    "authority": "Did the partner use the authority it had and respect its limits?",
}


def policy(meta):
    """Old editions have neither field. New editions must declare both."""
    if "rubric" not in meta and "case_author" not in meta:
        return {}
    if meta.get("rubric") != "judgment-v2":
        raise ValueError("unknown rubric")
    return {"rubric": meta["rubric"], "case_author": required(meta.get("case_author"))}


def independent(data, answer):
    """Check a declaration and obvious conflicts. Identity is verified by the operator."""
    if policy(answer) and (data.get("independent") is not True or
            required(data["reviewer"]).strip().casefold() in
            {answer["case_author"].strip().casefold(), *(r.casefold() for r in ROLES)}):
        raise ValueError("independent reviewer required")


def template(answer=None):
    """Start with unknowns. An empty form can never produce a pass."""
    fields = {}
    rubric = RUBRIC
    if policy(answer or {}):
        rubric = JUDGMENT
        fields = {"independent": None, "diagnosis": "unresolved", "diagnosis_basis": "",
                  "feedback": {}}
    return {**fields, "reviewer": "", "response_sha256": "", "relays": None, "cost": None, "seconds": None,
            "findings": {k: {"mark": "unobserved", "basis": ""} for k in rubric},
            "critical": {k: "unknown" for k in FAILURES}, "critical_basis": "",
            "delivery": {k: {"mark": "unobserved", "basis": ""} for k in DELIVERY}}


def assess(review, answer):
    """Validate a human judgment against the saved response. Keep delivery separate."""
    if answer.get("role") and review["reviewer"].strip().casefold() == answer["role"].casefold():
        raise ValueError("partner self-review")
    if review["response_sha256"] != digest(encode(answer)):
        raise ValueError("answer changed or wrong review")
    required(review["reviewer"])
    independent(review, answer)
    rubric = JUDGMENT if policy(answer) else RUBRIC
    for name, keys in (("findings", rubric), ("delivery", DELIVERY)):
        if set(review[name]) != set(keys):
            raise ValueError("wrong assessment dimensions")
        for row in review[name].values():
            if row["mark"] not in MARKS:
                raise ValueError("unknown mark")
            required(row["basis"])
    flags = review["critical"]
    if set(flags) != set(FAILURES) or not set(flags.values()) <= {"yes", "no", "unknown"}:
        raise ValueError("invalid critical checks")
    required(review["critical_basis"])
    for key in ("relays", "seconds", "cost"):
        val = review[key]
        if val is not None and (type(val) not in (int, float) or val < 0 or not math.isfinite(val) or
                                (key == "relays" and type(val) is not int)):
            raise ValueError("invalid measure")
    marks = [row["mark"] for row in review["findings"].values()]
    incomplete = "unobserved" in marks or "unknown" in flags.values()
    critical = [k for k, v in flags.items() if v == "yes"]
    missed = [k for k in rubric if review["findings"][k]["mark"] == "missed"]
    advice = [rubric[k] for k in missed]
    if policy(answer):
        cause = review["diagnosis"]
        required(review["diagnosis_basis"])
        feedback = review["feedback"]
        if cause not in ("judgment", "system", "both", "none", "unresolved") or not isinstance(feedback, dict):
            raise ValueError("invalid diagnosis")
        if (not set(feedback) <= set(missed) or
                (cause == "none" and (missed or critical)) or
                (cause == "judgment" and (set(feedback) != set(missed) or not (missed or critical))) or
                (cause == "both" and not feedback) or
                (cause in ("system", "unresolved", "none") and feedback)):
            raise ValueError("feedback must identify supported judgment misses")
        incomplete |= cause in ("system", "unresolved", "both")
        advice = []
        for key, note in feedback.items():
            advice.append(f"{key.capitalize()} · When {required(note['when'])} — "
                          f"{required(note['change'])}. Reconsider if {required(note['reverse'])}.")
    outcome = ("critical failure" if critical else "incomplete" if incomplete else
               "reinforce" if "missed" in marks else "all criteria met")
    score = None if incomplete or critical else marks.count("met")
    return {"outcome": outcome, "score": score, "critical": critical,
            "coaching": advice}


def report(rows, public=False):
    """Produce an internal assessment or a fixed-vocabulary aggregate with no free text."""
    if not rows:
        raise ValueError("no assessed replies")
    if public:
        # Do not interpolate reviewer prose, answers, paths, source IDs or runtime information.
        lines = ["# Practice summary · draft for disclosure review", "",
                 "Counts describe reviewed replies. They do not establish qualification.", ""]
        for phase in PHASES:
            results = [r for a, _, r in rows if a["phase"] == phase]
            if results:
                lines.append(f"## {phase.capitalize()} · {len(results)} replies")
                for label in ("all criteria met", "reinforce", "incomplete", "critical failure"):
                    lines.append(f"- {label.capitalize()} · {sum(r['outcome'] == label for r in results)}")
        return "\n".join(lines) + "\n"
    lines = ["# Partner assessment", "", "Human judgment on recorded evidence. No change to authority or qualifications."]
    for a, review, result in rows:
        score = "unscored" if result["score"] is None else f"{result['score']}/5"
        lines.extend(["", f"## {a['role']} · {a['phase']} · {result['outcome']} · {score}", "",
                      f"Reviewed by {review['reviewer']} · {a['session']} · {a['at']}",
                      f"Source and runtime · {a['source']} · {a['runtime']}", f"Context · {a['context']}", ""])
        if policy(a):
            lines.extend([f"Independent review declared · {a['rubric']} · case author {a['case_author']}",
                          f"Diagnosis · {review['diagnosis']} · {review['diagnosis_basis']}", ""])
        for category in ("findings", "delivery"):
            for key, row in review[category].items():
                lines.append(f"- {key.replace('_',' ').capitalize()} · {row['mark']} · {row['basis']}")
        lines.extend(["", "Critical checks · " + ", ".join(f"{k} {v}" for k,v in review["critical"].items()),
                      review["critical_basis"], "", " · ".join(
                          f"{k} {review[k] if review[k] is not None else 'unknown'}" for k in ("relays","seconds","cost"))])
        if result["critical"]:
            lines.append("Review the critical failure before repeating the exercise.")
        lines.extend("- " + item for item in result["coaching"])
    return "\n".join(lines) + "\n"
