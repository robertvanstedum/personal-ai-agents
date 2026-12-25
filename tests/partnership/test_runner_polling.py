from types import SimpleNamespace
from services.partnership_tasks.runner_door import RunnerDoor


def test_closed_or_obsolete_operations_rest_until_new_admission_or_fence():
    reads = []
    task = dict(state="completed", fence_generation=1, holder="worker-a")
    def read(kind, key):
        reads.append(key)
        return dict(task)
    door = RunnerDoor(None, principal="test", environment="dev", reader=SimpleNamespace(get=read),
                      seats={}, task_environment="synthetic")
    op = dict(task_id="T1", card_id="A", operation_id="O1", fence=1)
    door.admitted = lambda: [dict(op)]
    door.items = lambda card: [dict(step="other", state="waiting")]
    for _ in range(5):
        assert door.pass_once() == []
    assert len(reads) == 1
    task.update(state="working", fence_generation=2)
    op.update(card_id="B", operation_id="O2", fence=2)
    door.pass_once()
    door.pass_once()
    assert len(reads) == 3
    task.update(fence_generation=3)
    door.pass_once()
    door.pass_once()
    assert len(reads) == 4
    op.update(fence=3)
    door.pass_once()
    assert len(reads) == 5
