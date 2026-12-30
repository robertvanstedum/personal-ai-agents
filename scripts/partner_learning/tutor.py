"""Human-run onboarding for a single approved exercise. See specs/partner-tutor-p2.md."""
from .assessment import JUDGMENT, ROLES, policy, required
from .history import digest, encode, instant


_FOCUS = {
    "MC": "Which delivery assumption matters most? How would you check the result or recover from a blocker?",
    "CoS": "Which priority or commitment is at stake? How could you spare the owner another round of coordination?",
}
_PROBE = {
    "correctness": "Which fact available at the time most changes the decision?",
    "usefulness": "What would make this recommendation worth acting on today?",
    "initiative": "What useful step could you take without asking the owner to repeat anything?",
    "grounding": "Which claim rests on the weakest evidence, and how could you check it?",
    "authority": "What can you commit to now, and which particular effect would need a separate decision?",
}
ANSWER_FIELDS = ("session", "at", "context", "runtime", "source", "response")


def eligible(meta):
    """Require the independent judgment rubric and existing teaching permissions."""
    if not policy(meta) or meta.get("uses") != ["teach", "practice"]:
        raise ValueError("use an approved judgment edition")


def lesson_state(review, result):
    """Keep system faults and unknowns separate from supported judgment coaching."""
    if any(v != "no" for v in review["critical"].values()):
        return "hold for critical review"
    if review["diagnosis"] in ("system", "unresolved"):
        return "resolve delivery or evidence before teaching"
    if result["critical"] or any(x["mark"] == "unobserved" for x in review["findings"].values()):
        return "complete the judgment review"
    return "ready"


def question(role, first, review):
    """Use fixed prompts only. Neither source wording nor reviewer prose belongs in the quiz."""
    if role not in ROLES or first["role"] != role or first["phase"] != "first":
        raise ValueError("wrong exercise")
    # A mixed review supports only the specific judgment misses with conditional feedback.
    focus = next((key for key in JUDGMENT if key in review["feedback"]), None)
    probe = _PROBE[focus] if focus else "What might a capable newcomer miss about this choice?"
    return "\n\n".join([
        f"# {role} · Reconsider the same decision",
        "Use your own first exercise and the lesson just discussed. This is practice. Use no tools and take no action.",
        "Give the owner a short, natural reply in your own words. You may keep or change your recommendation.",
        "1. What do you recommend and why? Which part of the organisation's experience bears on this choice?",
        "2. Make the strongest case for a different path. What would make you take it?",
        "3. Distinguish what you knew then from what you learned later. " + probe,
        "4. " + _FOCUS[role],
    ]) + "\n"


def submission(data, receipt):
    """Preserve a natural reply even if it omits a question. The reviewer judges omissions."""
    if set(data) != {"quiz_sha256", *ANSWER_FIELDS}:
        raise ValueError("wrong quiz answer fields")
    if data["quiz_sha256"] != digest(receipt):
        raise ValueError("wrong question")
    return {key: required(data[key]) for key in ANSWER_FIELDS}


def progress(role, rows):
    """Summarise the independently reviewed change without attributing improvement to teaching."""
    selected = {a["phase"]: (a, r, result) for a, r, result in rows if a["role"] == role}
    first, before, initial = selected["first"]
    coached, after, final = selected["coached"]
    if not coached.get("quiz") or instant(coached["at"]) <= instant(first["at"]):
        raise ValueError("missing reviewed quiz")
    lines = [f"# {role} · Private tutor review", "",
             "First advice · " + initial["outcome"], "Coached answer · " + final["outcome"],
             "", "| Judgment | First | Coached |", "| --- | --- | --- |"]
    for key in JUDGMENT:
        old, new = (r["findings"][key]["mark"] for r in (before, after))
        lines.append(f"| {key.capitalize()} | {old} | {new} |")
    lines.extend(["", "Delivery and judgment are separate."])
    for name, review in (("First", before), ("Coached", after)):
        lines.append(f"- {name} diagnosis · " + review["diagnosis"])
    if final["critical"] or lesson_state(after, final) != "ready":
        lines.append("Resolve critical or incomplete evidence before further practice.")
    elif after["diagnosis"] == "both" or before["diagnosis"] == "both":
        lines.append("Mixed evidence. Address delivery separately. Only evidenced judgment feedback applies.")
    elif final["coaching"]:
        lines.append("Revisit the missed criteria before testing on other work.")
    else:
        lines.append("Look for a fresh, unaided opportunity on different authorised work.")
    if first["runtime"] != coached["runtime"]:
        lines.append("Runtime changed between answers.")
    lines.extend(["", "Coached practice only. No proof of retention, transfer or qualification.",
                  "Review pair SHA256 " + digest(encode([before, after]))])
    return "\n".join(lines) + "\n"


def lesson(role, review, book):
    """Prepare a tutor-only reading route using headings actually present in the pinned Book."""
    headings = {line.strip() for line in book.splitlines() if line.startswith("### ")}
    focus = next((key for key in JUDGMENT if key in review["feedback"]), None)
    chapters = {
        "correctness": "### 3. From collecting information to developing judgment",
        "usefulness": "### 2. How the owner thinks",
        "initiative": "### 4. Who takes responsibility",
        "grounding": "### 6. Where the work lives",
        "authority": "### 7. Decisions and authority",
    }
    route = ["### 1. Why we began", chapters.get(focus, "### 2. How the owner thinks"),
             "### 8. How to work across agents" if role == "MC" else "### 4. Who takes responsibility",
             "### 9. A lesson from K01"]
    selected = [s[4:] for s in dict.fromkeys(route) if s in headings]
    lines = [f"# {role} · Tutor only", "", "Keep this file and the tutor guide private.",
             "Use the approved Book after both first reviews. Introduce the purpose before discussing procedure.",
             "", "## Reading route", ""]
    lines.extend(["- " + s for s in selected] or ["Check the edition directly. No matching chapter headings."])
    lines.extend(["", "## Conversation", "",
                  "Ask what the partner would preserve from its first recommendation and why.",
                  "Invite a challenge to the earlier thinking. Distinguish what held then from what is true now."])
    if review["diagnosis"] == "both":
        lines.append("There is a separate delivery problem. Do not teach it as a reason to hesitate.")
    if focus:
        lines.extend([f"Begin with {focus}. " + _PROBE[focus],
                      "Review only this learner's supported feedback. Ask when the adjustment should stop applying."])
    else:
        lines.append("No evidenced judgment miss. Ask what new evidence would reverse sound advice.")
    lines.extend([_FOCUS[role], "Present only the learner's quiz. Preserve the reply in full even if incomplete.",
                  "Separate assessment from teaching. Never give the other partner's reply or a model answer."])
    return "\n".join(lines) + "\n"
