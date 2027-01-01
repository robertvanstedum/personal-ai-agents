"""Help partners find original wording without assigning a decision. See specs/partner-decision-memory-p2.md and specs/partner-handoff-recall-p2.md."""
import re

# Fixed headings prevent source text from entering host instructions. Even a negated phrase can match.
_TERMS = {
    "choice": r"decisions?|decided|chose|agreed|approved",
    "alternatives": r"alternatives?|options?|instead of|considered",
    "disposition": r"rejected|ruled out|deferred|set aside|on hold|left open|postponed|declined",
    "reason": r"because|rationale|trade[- ]?offs?|reason|constraint",
    "revisit": r"revisit|reconsider|unless|until|if that changes",
    "outcome": r"outcomes?|verified|failed|blocked|delivered|feedback",
    "change": r"corrections?|corrected|supersedes?|replaced|changed|reversed|withdrawn",
}
_WORDS = re.compile(r"\b(?:" + "|".join(f"(?P<{name}>{words})" for name, words in _TERMS.items()) + r")\b", re.I)
_LIMIT = 100_000


def _locations(text):
    first, last = {}, {}
    for match in _WORDS.finditer(text, 0, _LIMIT + 1):
        if match.end() > _LIMIT:
            break
        first.setdefault(match.lastgroup, match.span())
        last[match.lastgroup] = match.span()
    # Later evidence can change the advice. Keep an early option and a late correction in view.
    return {k: (last[k] if k in ("outcome", "change", "revisit", "disposition") else pos) for k, pos in first.items()}


def advice(role):
    """Offer role-specific guidance for a relevant choice. This never establishes authority."""
    focus = ("Check delivery and suggest a practical test." if role == "mc" else
             "Weigh the owner's priorities and commitments.")
    return ("For a choice, cite who chose what and why if known. Separate rejected, deferred, open and unknown "
            "paths. Check corrections and what would reopen a path. Give your own advice. " + focus +
            " History grants no authority to file or act.")


def _reconsider(places):
    """Use a prompt only on relevant originals. A word location is never an adopted correction."""
    if "change" in places:
        return ("Check whether the correction changed a fact, made an exception or replaced standing guidance. "
                "Apply only the supported scope. Keep other options open.")
    if {"revisit", "disposition"} & places.keys() and {"outcome", "choice"} & places.keys():
        return ("Compare the original constraint with a current observation. If it changed, reconsider the strongest "
                "alternative and say what would change your advice.")
    return ""


def opening(role, body, end):
    """Return word locations for an already accessible copy. No text, ruling or additional reads."""
    places = _locations(body)
    if not places:
        return []
    key, base = ("start", 1) if role == "mc" else ("offset", 0)
    # A jump includes some preceding context, even when a word falls across the first page boundary.
    spots = []
    for kind, (pos, stop) in places.items():
        if stop <= end:
            spots.append(kind + " here")
        else:
            spots.append(f"{kind} {key} {max(0, pos - 240) + base}")
    limit = " First 100,000 characters only." if len(body) > _LIMIT else ""
    jump = (" Repeat this reference at the suggested position. A jump skips text."
            if any(stop > end for _, stop in places.values()) else "")
    return ["Possible wording only. Check the source." + jump + limit + " " + ", ".join(spots) + ".",
            advice(role)] + [hint for hint in [_reconsider(places)] if hint]


def passages(rows):
    """Point to admitted passage numbers, never the matched words or an inferred status."""
    found = []
    for i, row in enumerate(rows[:11], 1):
        if not isinstance(row, dict) or any(row.get(k, False) is not False for k in ("private", "revoked", "off_record")):
            continue
        text = row.get("passage")
        if not isinstance(text, str) or not isinstance(row.get("cite"), str) or not row["cite"]:
            continue
        for kind in _locations(text[:12000]):
            found.append(f"{kind} #{i}")
    if not found:
        return ""
    return " Possible wording by retained position (keyword, meaning, adjacent). " + ", ".join(found[:12]) + "."


# Record-level annotations apply to the source as a whole, including when it quotes a discarded idea.
RECORD_GUIDE = ("Decision status describes the record, never every idea within it. Check the scope, reasons and "
                "alternatives. If successor evidence is unavailable, leave the replacement unknown.")
_FIELDS = {
    "decision_status": ("deliberation", "proposed", "approved", "rejected", "withdrawn", "superseded"),
    "decision_authority": ("owner_event", "record_event", "not_approved"),
    "decision_gap": ("successor_evidence_unavailable",),
}


def record_fields(hit):
    """Retain known Vault annotations only. Never forward successor content or infer a missing value."""
    return {k: hit[k] for k, allowed in _FIELDS.items() if hit.get(k) in allowed}


# These labels locate possible evidence. In particular, "no rollback" still deserves inspection.
_HANDOFF_CUES = {
    "scope": re.compile(r"\b(?:approv\w*|authoriz\w*|clearance|cleared|permission|window)\b", re.I),
    "reported change": re.compile(r"\b(?:deployed|installed|completed?|removed|running|verified|live)\b", re.I),
    "reversal": re.compile(r"\b(?:rollback|rolled back|reverted|revoked|withdrawn|superseded|cancelled|canceled)\b", re.I),
}


def handoff_review(role, visible, offset, more):
    """Point both partners to dated claims on this page. Never infer delivery, authority or a successor from word matches."""
    rows = [row for row in visible[:8] if row.get("source") == "handoff"]
    if not rows:
        return {}, []
    # A file can contain multiple workstreams. Even equal timestamps may be inherited from a heading.
    dated = [r for r in rows if r.get("happened_at") is not None]
    latest = max((r["happened_at"] for r in dated), default=None)
    refs = [r["no"] for r in dated if r["happened_at"] == latest]
    facts = dict(latest_dated_on_page=refs, partial_page=bool(offset or more),
                 undated=[r["no"] for r in rows if not r.get("happened_at")], effect="unverified")
    hints = []
    if refs:
        hints.append("Newest dated handoff on this page: " + ", ".join(f"o-{n}" for n in refs) +
                     ". Open the original. Compare only the same work, scope and owner. Equal dates cannot settle order.")
    # Search result order cannot settle which service changed. Give only visible references, never inferred states.
    cues = {kind: [r["no"] for r in rows if rx.search(str(r.get("excerpt") or ""))]
            for kind, rx in _HANDOFF_CUES.items()}
    facts["possible_evidence"] = {k: v for k, v in cues.items() if v}
    if facts["possible_evidence"]:
        hints.append("Possible wording only. " + ". ".join(k + " " + ", ".join(f"o-{n}" for n in v)
                     for k, v in facts["possible_evidence"].items()) + ". Check for negation and later changes.")
    if facts["partial_page"] or facts["undated"]:
        hints.append("Incomplete chronology. Check the other pages or undated entries before deciding what still stands.")
    hints.append("Resolve the latest applicable change before repeating work. A request, clearance and observed outcome are distinct. "
                 "If the evidence conflicts, name the gap and say what would change your advice.")
    if any(re.search(r"\b(?:deploy\w*|portal|scheduler|rollout|rollback|staging|production)\b",
                     str(r.get("excerpt", "")), re.I) for r in rows):
        hints.append("Check each service, environment and running revision separately, including any rollback. "
                     "A newer build alone proves no deployment. " +
                     ("Verify the live result before claiming success." if role == "mc" else
                      "Separate the owner's authorization from operational readiness."))
    return facts, hints
