"""The filled-form check: every answer cites a source or says not known yet."""
from core.partner_notes.form_check import check

HEAD = "| No. | Question | Answer, in the client's words | Not known yet |\n|---|---|---|---|\n"


def rows(*lines):
    return HEAD + "\n".join(lines) + "\n"


def test_sourced_answer_and_ticked_unknown_are_clean():
    text = rows("| 1 | Problem? | Orders get lost (src: call notes 13 Dec, line 4) | ☐ |",
                "| 2 | Who feels it? | | ☒ |",
                "| 3 | Tried? | Not known yet | ☐ |",
                "| 4 | Outcome? | | [x] |")
    assert check(text) == []


def test_unsourced_skipped_and_contradictory_rows_are_found():
    text = rows("| 1 | Problem? | Orders get lost | ☐ |",
                "| 2 | Who? | | ☐ |",
                "| 3 | Tried? | Spreadsheet (src: notes) | ☒ |")
    assert [(f.line, f.problem) for f in check(text)] == [(3, "no_source"), (4, "skipped"), (5, "contradiction")]


def test_tables_without_an_answer_column_are_left_alone():
    text = "| Tool | Cost |\n|---|---|\n| X | 5 |\n\n" + rows("| 1 | Q | | ☐ |")
    assert [f.problem for f in check(text)] == ["skipped"]


def test_form_two_style_tables_without_the_box_column():
    text = ("| Question | Answer |\n|---|---|\n| Normal week? | Mostly invoices (src: interview 1) |\n"
            "| Biggest sink? | |\n| Copy by hand? | Not known yet |\n")
    assert [(f.line, f.problem) for f in check(text)] == [(4, "skipped")]


def test_a_source_tag_must_name_a_source():
    assert [f.problem for f in check(rows("| 1 | Q | Yes (src: ) | ☐ |"))] == ["no_source"]



def test_v02_calculations_and_proposed_judgments_count_as_sourced():
    text = rows("| 1 | Q | 12 hours a week (calc from: form 3 rows 2 and 4, src: owner call) | ☐ |",
                "| 2 | Q | proposed: start with returns (basis: highest volume, form 3) | ☐ |",
                "| 3 | Q | proposed: start with returns | ☐ |",
                "| 4 | Q | 12 hours a week (calc from: ) | ☐ |")
    assert [(f.line, f.problem) for f in check(text)] == [(5, "no_source"), (6, "no_source")]


def test_scorecard_evidence_column_and_question_mark_rating():
    head = "| Dimension | The question | Rating | Evidence (src: ) |\n|---|---|---|---|\n"
    text = head + "\n".join(["| Workflow | Clear? | 3 | Written down in form 3 (src: workshop 13 Dec) |",
                             "| Data | Reachable? | ? | |",
                             "| People | Owner? | 2 | Owner has two hours a week |",
                             "| Value | Baseline? | | |"]) + "\n"
    assert [(f.line, f.problem) for f in check(text)] == [(5, "no_source"), (6, "skipped")]
