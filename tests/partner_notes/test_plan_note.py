from core.partner_notes import daily_note, plan_note

PLAN = """# Plan: Example initiative

## The three tracks

| Track | Holder | Week 1 | Week 2 |
|---|---|---|---|
| **A. Practice** | CoS | Reviews back. Intake held. | Assessment finished. |
| **B. Skills** | MC | First three built. | Next ones. |

## Needs the owner this week

1. Read and edit this page.
2. Decide which model runs it.
3. ~~Merge the thing.~~ Settled.
4. A fourth open item.
5. A fifth open item.

## Where things are
"""
PATH = "initiatives/INIT-2026-0099-example/PLAN.md"


def test_shape_and_key():
    note = plan_note.compose(PATH, PLAN)
    lines = note["text"].splitlines()
    assert lines[0] == "PLAN INIT-2026-0099: Example initiative"
    assert note["key"] == "PLAN INIT-2026-0099"
    assert lines[1] == "A. Practice: Reviews back. Intake held."
    assert lines[2].startswith("B. Skills:")
    assert lines[3].startswith("Needs you: Read and edit this page.; Decide which model")
    assert lines[-1] == PATH
    assert len(note["text"]) <= plan_note.LIMIT


def test_struck_item_is_not_open_and_only_three_listed():
    note = plan_note.compose(PATH, PLAN)
    assert "Merge the thing" not in note["text"]
    assert "A fourth open item" in note["text"]
    assert "fifth" not in note["text"]
    assert daily_note.needs_you(PLAN)[:3] == ["Read and edit this page.", "Decide which model runs it.", "A fourth open item."]


def test_label_decide_only_when_an_open_item_starts_with_decide():
    assert plan_note.compose(PATH, PLAN)["label"] == "decide"
    assert plan_note.compose(PATH, PLAN.replace("2. Decide which", "2. Pick which"))["label"] == "fyi"


def test_long_plan_stays_under_the_limit():
    big = PLAN.replace("Reviews back. Intake held.", "word " * 200).replace("Read and edit this page.", "long " * 200)
    assert len(plan_note.compose(PATH, big)["text"]) <= plan_note.LIMIT


def test_no_initiative_id_is_refused():
    import pytest
    with pytest.raises(ValueError):
        plan_note.compose("PLAN.md", PLAN)


def test_compose_all_reads_plans_and_skips_symlinks(tmp_path):
    d = tmp_path / "initiatives" / "INIT-2026-0099-example"
    d.mkdir(parents=True)
    (d / "PLAN.md").write_text(PLAN)
    other = tmp_path / "initiatives" / "INIT-2026-0098-x"
    other.mkdir()
    (other / "PLAN.md").symlink_to(d / "PLAN.md")
    notes = plan_note.compose_all(tmp_path)
    assert [n["initiative"] for n in notes] == ["INIT-2026-0099"]
