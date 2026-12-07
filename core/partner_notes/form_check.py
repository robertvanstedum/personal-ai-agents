"""Check a filled assessment form for invented answers (INIT-2026-0026 plan, need 4).

The forms (INIT-2026-0027 ``ASSESSMENT_PACKAGE``) are markdown tables with an answer column and, in form 1, a "Not known yet" box.
The rule from the plan: use only what the client said or what is in the folder; mark the rest "not known yet". So every answer row
must be exactly one of:

* an answer that carries a source tag, ``(src: <where it came from>)``, in the answer cell; a figure worked out from sourced figures,
  ``(calc from: <which>)``; or a judgment marked ``proposed`` with ``(basis: <why>)`` (v0.2 of the package allows exactly these three); or
* an empty answer with the "not known yet" box ticked (``☒``, ``☑``, ``[x]``), or the answer cell reading "not known yet", or, in
  the scorecard, a rating of ``?``.

An "Answer" column is checked, and so is an "Evidence" column (form 5).

Refused: an answer with no source tag (could be invented); an empty answer with nothing ticked (skipped); an answer that is also
marked not known (contradiction). This checks the form's shape, not whether the answer is true: a person still reads the sources.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_SRC = re.compile(r"\((?:src|calc from):\s*\S[^)]*\)", re.I)
_PROPOSED = re.compile(r"\bproposed\b.*\(basis:\s*\S[^)]*\)", re.I | re.S)
_TICK = re.compile(r"☒|☑|\[x\]", re.I)
_NOT_KNOWN = re.compile(r"^\s*not known yet\b", re.I)
_SEPARATOR = re.compile(r"^\|?\s*:?-{2,}")


@dataclass(frozen=True)
class Finding:
    line: int
    problem: str        # no_source | skipped | contradiction
    row: str


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def check(text: str) -> list[Finding]:
    """Findings for every answer row in every table that has an "Answer" column. A blank form returns one ``skipped`` per row."""
    findings: list[Finding] = []
    answer_col = box_col = rating_col = None
    header_seen = False
    for number, line in enumerate(text.splitlines(), 1):
        if not line.lstrip().startswith("|"):
            answer_col = box_col = rating_col = None
            header_seen = False
            continue
        if _SEPARATOR.match(line.strip()):
            continue
        cells = _cells(line)
        if not header_seen:
            header_seen = True
            lowered = [c.lower() for c in cells]
            answer_col = next((i for i, c in enumerate(lowered) if c.startswith(("answer", "evidence"))), None)
            rating_col = next((i for i, c in enumerate(lowered) if c.startswith("rating")), None)
            box_col = next((i for i, c in enumerate(lowered) if c.startswith("not known")), None)
            continue
        if answer_col is None or answer_col >= len(cells):
            continue
        answer = cells[answer_col]
        ticked = (bool(box_col is not None and box_col < len(cells) and _TICK.search(cells[box_col])) or bool(_NOT_KNOWN.match(answer))
                  or bool(rating_col is not None and rating_col < len(cells) and cells[rating_col] == "?"))
        has_answer = bool(answer) and not _NOT_KNOWN.match(answer)
        if has_answer and ticked:
            findings.append(Finding(number, "contradiction", line.strip()[:120]))
        elif has_answer and not (_SRC.search(answer) or _PROPOSED.search(answer)):
            findings.append(Finding(number, "no_source", line.strip()[:120]))
        elif not has_answer and not ticked:
            findings.append(Finding(number, "skipped", line.strip()[:120]))
    return findings
