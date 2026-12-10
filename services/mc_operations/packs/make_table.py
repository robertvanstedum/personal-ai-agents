#!/usr/bin/env python3
"""Writes light/TABLE.md: every sentence of the current persona, and where the light pack puts it.

    python3 services/mc_operations/packs/make_table.py          # write
The sentences and their character counts are read from the release files, so none can be dropped silently:
a sentence with no decision, or a decision with no sentence, stops the run.
"""
from __future__ import annotations

import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
RELEASE = HERE.parent / "personas/mc-chat/releases/0.1.36"
FILES = ("SOUL.md", "AGENTS.md", "RUNTIME.openclaw.md")
KEEP, MOVE, DROP = "keep", "move", "drop"
SOUL, AG, RT = "light SOUL", "light AGENTS", "light RUNTIME"

# (file letter, sentence number): (decision, where it goes or why it goes)
D = {}


def d(letter, numbers, decision, where):
    for n in numbers:
        assert (letter, n) not in D, (letter, n)
        D[(letter, n)] = (decision, where)


d("S", [1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 22], KEEP, SOUL + " (shortened)")
d("S", [3], DROP, "manner already carried by 'long-time colleague' and 'never invent'")
d("S", [13, 18, 21, 26], DROP, "said again elsewhere in the light text")
d("S", [14, 15, 16, 17, 19, 20], KEEP, AG + ", How you work")
d("S", [23], MOVE, "ARCHITECTURE.md (a platform rule, not a way of answering)")
d("S", [24, 25, 27], KEEP, AG + ", How you work")
d("S", [28, 29, 30, 31, 32], KEEP, SOUL + ", language (shortened)")
d("S", [33], MOVE, "the language personas' own design documents")
d("A", [1], KEEP, AG + " (version heading: light-1)")
d("A", [2], DROP, "implied by the rules that follow")
d("A", [3, 4, 5], KEEP, AG + ", How you work")
d("A", [6], KEEP, SOUL + " (never invent) and " + AG + " (say what you could not read)")
d("A", [7], MOVE, "skill mc-building already says keep records in governed memory; preferences stay in " + AG)
d("A", [8], KEEP, AG + ", Limits")
d("A", [9, 10, 11, 12], KEEP, AG + ", How you work")
d("A", [13, 14, 15], KEEP, AG + ", Limits")
d("A", [16, 17], KEEP, AG + ", How you work (shortened)")
d("A", [18], MOVE, "skill mc-confirm-release (published code or a green test is not proof)")
d("A", [19], MOVE, "skill mc-front-door already says check it isn't already there")
d("A", [20, 21, 22, 23, 24], KEEP, AG + ", How you work")
d("A", [25], DROP, "heading")
d("A", [26, 27, 28], KEEP, AG + ", How you work (one line)")
d("A", [29, 30, 31], DROP, "a worked example; the rule above it stays")
d("A", [32], KEEP, AG + ", How you work")
d("A", [33], DROP, "one phrase from one past miss; 'start tasks only when he asks' covers it")
d("A", [34], KEEP, AG + ", How you work")
d("A", [35], DROP, "heading")
d("A", [36, 37], KEEP, AG + ", How you work")
d("A", [38], MOVE, "skill mc-front-door already says it")
d("A", [39, 40], KEEP, AG + ", How you work")
d("A", [41, 42], MOVE, "skill mc-give-status")
d("A", [43], MOVE, "skills mc-confirm-release (delivery record, GitHub) and mc-give-status")
d("A", [44], KEEP, AG + ", How you work")
d("A", [45], MOVE, "skill mc-give-status (waiting decisions) and mc-building (Build supervision)")
d("A", [46, 47, 48], KEEP, AG + ", When this happens (now a table)")
d("A", [49], DROP, "why the tool exists; the instruction to use it stays")
d("A", [50, 51], KEEP, AG + ", When this happens (now a table)")
d("A", [52], MOVE, "skill mc-corrections already says it")
d("R", [1], KEEP, RT)
d("R", [2], DROP, "build note, not an instruction")
d("R", [3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13], KEEP, RT + " (shortened)")

CHANGED = {
    ("R", 12): "The light text excepts MC's own workspace skills and handbook, which the old line also forbade reading.",
}
ADDED = [
    (SOUL, "What the owner is after (a mini-moi he can leave alone; builds that keep moving; public claims that are true)."),
    (AG, "Never say live, safe to merge, tests pass or all well without having read it in this turn."),
    (AG, "The three guards, by name."),
    (AG, "Merge, release, approval, money, publishing outside are his call."),
    (AG, "The table of when to open which skill."),
    (RT, "Excepts workspace skills and handbook from the never-read line."),
]


def sentences(name: str):
    n = 0
    for line in (RELEASE / name).read_text().split("\n"):
        if line.strip():
            for s in re.split(r'(?<=[.!?]) (?=[A-Z"“`])', line):
                n += 1
                yield n, s


def render() -> str:
    seen, totals, body = set(), {KEEP: [0, 0], MOVE: [0, 0], DROP: [0, 0]}, []
    for name in FILES:
        letter = name[0]
        body += ["", f"## {name} ({len((RELEASE / name).read_text())} characters)", "",
                 "| # | Chars | Current text | Decision | Where, or why |", "|---|---|---|---|---|"]
        for n, text in sentences(name):
            decision, where = D[(letter, n)]
            seen.add((letter, n))
            totals[decision][0] += 1
            totals[decision][1] += len(text)
            if (letter, n) in CHANGED:
                where += ". " + CHANGED[(letter, n)]
            cell = text.replace("|", "\\|")
            body.append(f"| {letter}{n} | {len(text)} | {cell} | {decision} | {where} |")
    unused = set(D) - seen
    assert not unused, f"decisions with no sentence: {sorted(unused)}"
    old = {n: len((RELEASE / n).read_text()) for n in FILES}
    new = {n: len((HERE / "light" / n).read_text()) for n in FILES}
    head = ["# The current persona (0.1.36), sentence by sentence, against the light pack", "",
            "Made by `packs/make_table.py`. For the owner's approval; nothing here is released.", "",
            "| File | Current | Light |", "|---|---|---|"]
    head += [f"| {n} | {old[n]} | {new[n]} |" for n in FILES]
    head += [f"| **All three** | **{sum(old.values())}** | **{sum(new.values())}** |", "",
             "A handbook block of about 600 characters is added to AGENTS.md at start, for both packs.", "",
             "| Decision | Sentences | Characters |", "|---|---|---|"]
    head += [f"| {k} | {v[0]} | {v[1]} |" for k, v in totals.items()]
    head += ["", "## Skills", "",
             "| Skill | In the light pack |", "|---|---|",
             "| mc-advise-merge | new |", "| mc-confirm-release | new; takes in all of mc-delivery |",
             "| mc-give-status | new |", "| mc-delivery | not listed; folded into mc-confirm-release |",
             "| mc-building, mc-corrections, mc-front-door, mc-guildhall, minimoi-engineering | carried byte for byte |",
             "", "## Added in the light pack (not in the current persona)", "", "| Where | What |", "|---|---|"]
    head += [f"| {w} | {t} |" for w, t in ADDED]
    return "\n".join(head + body) + "\n"


if __name__ == "__main__":
    (HERE / "light" / "TABLE.md").write_text(render())
    print("wrote light/TABLE.md")
