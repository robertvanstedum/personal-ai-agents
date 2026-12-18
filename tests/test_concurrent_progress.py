"""#388 replay criteria for synthetic barrier traces, not a live acceptance verdict."""
import pytest


def check_progress(events):
    """Compare the observed milestones per lead, never counting queue receipts as answers."""
    expected = [("A", "waiting"), ("B", "queued"), ("B", "answered"), ("A", "reviewing"), ("B", "answered"), ("A", "result")]
    seen = {"MC": [], "CoS": []}
    for lead, conversation, event in events:
        if lead not in seen or conversation not in ("A", "B"):
            raise ValueError("wrong lead or conversation")
        seen[lead].append((conversation, event))
    for lead, observed in seen.items():
        if observed != expected:
            raise ValueError(f"{lead} missing, misdirected or out-of-order progress: {observed}")


def trace():
    for conv, event in (("A", "waiting"), ("B", "queued"), ("B", "answered"),
                        ("A", "reviewing"), ("B", "answered"), ("A", "result")):
        for lead in ("MC", "CoS"):
            yield lead, conv, event


def test_both_leads_make_independent_progress():
    check_progress(list(trace()))


@pytest.mark.parametrize("index", [2, 3, 4, 5, 8, 9, 10, 11])
def test_receipt_missing_duplicate_or_misdirected_answer_fails(index):
    events = list(trace())
    lead, conv, event = events[index]
    for replacement in ([], [(lead, conv, "queued" if event != "queued" else "answered")], [events[index]] * 2,
                        [(lead, "A" if conv == "B" else "B", event)],
                        [("CoS" if lead == "MC" else "MC", conv, event)]):
        with pytest.raises(ValueError):
            check_progress(events[:index] + replacement + events[index + 1:])
