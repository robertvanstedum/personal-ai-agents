"""What both language tutors hold a review to, before it is shown or kept as a reviewed session.

Pillar 3 finding F9 (30 December 2026): on ten stored German reviews a declined news article was saved as an ordinary
session, likely mishearings were listed as the learner's errors, and several next-focus lines named only a topic.
The owner's decision the same day: such a session is still kept (specs/keep-all-tutor-sessions.md stands) and is
marked not reviewed, so nothing downstream treats it as a review.

Three things live here, the same for German and Portuguese:
  RULES            the instructions added to each reviewer's prompt
  transcript_issue a check made before any reviewer is called
  normalise        the reviewer's answer made into one shape, with what fixed code can see set right
"""
from __future__ import annotations

import re

_NOISE = re.compile(r"\b(?:misheard|mis-heard|mishearing|speech[- ]recognition|recogni[sz]ed as|transcription (?:error|artifact|artefact|noise)"
                    r"|likely (?:heard|transcribed)|probably (?:heard|transcribed)|asr)\b", re.I)
_EXAMPLE = re.compile(r"[\"“”„‚‘’'«»→]|\b(?:e\.g\.|z\. ?B\.|for example|such as|as in|por exemplo)")

RULES = """\
Before reviewing, decide whether this is a practice conversation in the target language at all. If it is not (a pasted
article, text in another language, an empty or non-speech transcript), set "reviewable" to false, say why in
"not_reviewable_reason" and in "overall_summary", and leave "errors" empty and "next_focus" an empty string.

When there is too little to judge (one or two short learner turns, or clipped turns only), say so in
"overall_summary". Give at most one correction, only if it is clear, and make no general claim about the learner's
level. If nothing can be judged, set "reviewable" to false.

Every "correction" must itself be fully grammatical. Check the whole corrected line again before you return it, not
only the part you changed: the auxiliary, the gender, the case and the word order. If you are not certain of the
correct form, omit the item.

If you judge that a form was probably misheard by speech recognition, it is not a learner error. Leave it out of
"errors" and list the form in "recognition_noise". Never write a sentence the learner did not say as their original
or as their intended line.

"next_focus" names one pattern and quotes one example from this session, for instance: Perfekt with sein for verbs of
movement, as in "ich bin geblieben". A line that only names a topic is not a next focus; leave it empty instead.

"""

SCHEMA_FIELDS = ('  "reviewable": true,\n  "not_reviewable_reason": "",\n  "recognition_noise": ["forms left out as probably misheard"],\n')


def with_rules(prompt: str, marker: str) -> str:
    """The reviewer's prompt with RULES before its schema and the three fields first in it. ``marker`` is the line that
    opens the schema; a prompt without it is returned with the rules at its end, never silently unchanged."""
    if marker not in prompt:
        return prompt + "\n\n" + RULES
    head, tail = prompt.split(marker, 1)
    return head + RULES + marker + tail.replace("{\n", "{\n" + SCHEMA_FIELDS, 1)


def transcript_issue(turns) -> str | None:
    """Why this transcript cannot be reviewed at all, or None. Fixed code, no model.

    Only an empty one. One long undivided text is NOT refused here: pasting a text for analysis is a kept use of both
    pages (tests/test_language_analysis_ff07.py), so whether it is practice in the language is the reviewer's call,
    answered in "reviewable"."""
    texts = [str(t.get("text") or "").strip() for t in turns or () if isinstance(t, dict)]
    texts = [t for t in texts if t]
    if not texts:
        return "The transcript is empty."
    return None


def not_reviewed(reason: str) -> dict:
    return {"overall_summary": reason, "errors": [], "strengths": [], "next_focus": "", "topics": [], "vocabulary": [],
            "recognition_noise": [], "reviewable": False, "not_reviewable_reason": reason, "review_flags": []}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def normalise(parsed: dict) -> dict:
    """The reviewer's parsed answer in the stored shape. A review that declines keeps its words and nothing else."""
    summary = parsed.get("overall_summary", "")
    if parsed.get("reviewable") is False:
        reason = parsed.get("not_reviewable_reason")
        out = not_reviewed(reason if isinstance(reason, str) and reason.strip() else "The reviewer could not review this transcript.")
        out["overall_summary"] = summary if isinstance(summary, str) and summary.strip() else out["overall_summary"]
        return out
    errors, noise, flags = [], [str(n) for n in _list(parsed.get("recognition_noise")) if n], []
    for item in _list(parsed.get("errors")):
        if isinstance(item, dict):
            original, correction = str(item.get("original") or "").strip(), str(item.get("correction") or "").strip()
            if original and original.casefold() == correction.casefold():
                continue                                        # nothing was corrected
            if _NOISE.search(str(item.get("explanation") or "")):
                noise.append(original or correction)            # the review itself says it was probably misheard
                continue
        errors.append(item)
    if noise and len(errors) < len(_list(parsed.get("errors"))):
        flags.append("recognition_noise_moved")
    focus = parsed.get("next_focus", "")
    focus = focus if isinstance(focus, str) else ""
    if focus.strip() and not _EXAMPLE.search(focus):
        flags.append("next_focus_generic")                      # kept for the learner to read; not for carrying forward
    return {"overall_summary": summary, "errors": errors, "strengths": _list(parsed.get("strengths")), "next_focus": focus,
            "topics": _list(parsed.get("topics")), "vocabulary": _list(parsed.get("vocabulary")),
            "recognition_noise": noise, "reviewable": True, "not_reviewable_reason": "", "review_flags": flags}


def status(feedback) -> str:
    """"reviewed" or "not_reviewed": what a stored session says about itself, and what any learning loop must ask."""
    return "not_reviewed" if isinstance(feedback, dict) and feedback.get("reviewable") is False else "reviewed"
