"""MC is told what changed in its tracked work since its last confirmed answer (chain break 7, 9 Dec)."""
from minimoi_portal.guild_ui import work_changes as W


class Client:
    def __init__(self, found):
        self.found = found

    def find_work(self, query=""):
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def _found(proposal=True, task_state=None, step=None):
    work = []
    if proposal:
        work.append({"type": "proposal", "id": "P-1", "title": "Snooze button", "state": "waiting for the owner's confirmation"})
    if task_state:
        row = {"type": "task", "id": "TK-1", "title": "Snooze button", "state": task_state, "proposal_id": "P-1"}
        if step:
            row["steps"] = [step]
        work.append(row)
    return {"work": work, "older": [], "total": len(work)}


def test_first_turn_is_a_baseline_and_old_work_is_never_news(tmp_path):
    assert W.line(str(tmp_path), Client(_found(task_state="working"))) == ("", None)
    assert W.line(str(tmp_path), Client(_found(task_state="working"))) == ("", None)


def test_the_owners_confirmation_approval_and_returned_work_are_named_once_after_a_confirmed_answer(tmp_path):
    root = str(tmp_path)
    W.line(root, Client(_found()))                                                   # baseline: one waiting proposal
    text, sigs = W.line(root, Client(_found(proposal=False, task_state="working")))
    assert "the owner confirmed proposal P-1" in text and "task TK-1" in text and sigs
    W.save(root, sigs)
    step = {"task_id": "TK-2", "title": "Build it", "holder": "claude-code", "state": "working",
            "work_card": "approved by the owner and handed over", "worker": "builder: a simulated worker (fakework). No model runs",
            "returned_sets": 0}
    text, sigs = W.line(root, Client(_found(proposal=False, task_state="working", step=step)))
    assert "approved by the owner and handed over" in text and "simulated worker" in text
    W.save(root, sigs)
    text, sigs = W.line(root, Client(_found(proposal=False, task_state="working", step={**step, "returned_sets": 1})))
    assert "returned work (1 set(s)) that waits for you" in text
    again, _ = W.line(root, Client(_found(proposal=False, task_state="working", step={**step, "returned_sets": 1})))
    assert again == text                                                              # not confirmed: told again, never lost
    W.save(root, sigs)
    assert W.line(root, Client(_found(proposal=False, task_state="working", step={**step, "returned_sets": 1}))) == ("", None)


def test_a_new_proposal_is_mcs_own_doing_and_an_unreadable_service_changes_nothing(tmp_path):
    root = str(tmp_path)
    W.line(root, Client({"work": [], "older": [], "total": 0}))
    assert W.line(root, Client(_found())) == ("", None)
    assert W.line(root, Client(RuntimeError("down"))) == ("", None) and W.line(root, None) == ("", None)
