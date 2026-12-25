"""Cross-process locks for the approved CoS two-slot trial.

One interactive hold and one review hold may overlap only when their
conversations differ. Lane(...) with split omitted stays one exclusive lock
over both slots. A separate process observes the kernel locks independently. The yielded value is a bool. A review hold
does not grant a tool or publication object.
"""
from pathlib import Path
import os
import subprocess
import sys
import textwrap
import time

import pytest

from core.lead_wake.lane import Lane


ROOT = Path(__file__).resolve().parents[2]
CHILD = textwrap.dedent(
    """\
    import sys
    import time
    from pathlib import Path
    from core.lead_wake.lane import Lane

    root, mode, environment, conversation, review, ready, release, behavior, blocking = sys.argv[1:10]
    kwargs = {"environment": environment, "lead": "cos"}
    if mode in ("split", "split-bare"):
        kwargs["split"] = True
    lane = Lane(Path(root), **kwargs)
    hold = {"blocking": blocking == "1"}
    if mode == "split":
        hold["conversation_id"] = conversation
        hold["review"] = review == "1"
    elif review == "1":
        hold["review"] = True
    if blocking == "1" and behavior == "contend":
        with lane.hold(**dict(hold, blocking=False)) as first:
            if first:
                sys.exit(4)
        Path(ready + ".blocked").write_text("blocked")
    with lane.hold(**hold) as held:
        if held is not True:
            sys.exit(2)
        Path(ready).write_text("held")
        if behavior == "raise":
            raise RuntimeError("drop lock")
        if behavior == "exit":
            sys.exit(0)
        deadline = time.monotonic() + 20
        while not Path(release).exists():
            if time.monotonic() > deadline:
                sys.exit(3)
            time.sleep(0.02)
    """
)


def _child(tmp, *, mode, environment="dev", conversation="A", review=False, behavior="wait", blocking=True):
    stamp = f"{os.getpid()}-{time.monotonic_ns()}"
    ready, release = tmp / f"ready-{stamp}", tmp / f"release-{stamp}"
    proc = subprocess.Popen(
        [
            sys.executable, "-c", CHILD, str(tmp), mode, environment, conversation,
            "1" if review else "0", str(ready), str(release), behavior,
            "1" if blocking else "0",
        ],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")},
    )
    return proc, ready, release


def _wait_ready(proc, ready, timeout=15):
    deadline = time.monotonic() + timeout
    while not ready.exists():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise AssertionError(f"holder exited {proc.poll()} before lock")
        time.sleep(0.02)


def _release(proc, release, timeout=10):
    release.write_text("go")
    try:
        code = proc.wait(timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(5)
        raise AssertionError("holder stayed after release")
    assert code == 0, code


class Held:
    def __init__(self, tmp, **kwargs):
        self.proc, self.ready, self.release = _child(tmp, **kwargs)
        _wait_ready(self.proc, self.ready)

    def stop(self):
        _release(self.proc, self.release)

    def kill(self):
        self.proc.kill()
        self.proc.wait(5)


def _split(root, conversation, review=False, environment="dev"):
    lane = Lane(root, environment=environment, lead="cos", split=True)
    with lane.hold(blocking=False, conversation_id=conversation, review=review) as held:
        assert type(held) is bool
        return held


def _old(root, environment="dev"):
    lane = Lane(root, environment=environment, lead="cos")
    with lane.hold(blocking=False) as held:
        assert type(held) is bool
        return held


def test_cross_process_slots_overlap_only_across_conversations(tmp_path):
    interactive = Held(tmp_path, mode="split", conversation="A", review=False)
    review = None
    try:
        review = Held(tmp_path, mode="split", conversation="B", review=True)
        assert _split(tmp_path, "C", review=False) is True
        assert _split(tmp_path, "C", review=True) is False
        assert _split(tmp_path, "A", review=True) is False
        assert _split(tmp_path, "B", review=False) is False
        assert _old(tmp_path) is False
    finally:
        if review is not None:
            review.stop()
        interactive.stop()
    assert _split(tmp_path, "A", review=False) is True
    assert _split(tmp_path, "B", review=True) is True
    assert _old(tmp_path) is True


def test_default_review_is_the_interactive_slot(tmp_path):
    holder = Held(tmp_path, mode="split", conversation="A", review=False)
    try:
        lane = Lane(tmp_path, environment="dev", lead="cos", split=True)
        with lane.hold(blocking=False, conversation_id="B") as held:
            assert held is True
        with lane.hold(blocking=False, conversation_id="A") as same:
            assert same is False
        assert _split(tmp_path, "B", review=True) is True
    finally:
        holder.stop()


def test_blocking_same_conversation_waits_for_the_other_class(tmp_path):
    holder = Held(tmp_path, mode="split", conversation="A", review=False)
    proc, ready, release = _child(tmp_path, mode="split", conversation="A", review=True, behavior="contend")
    try:
        _wait_ready(proc, Path(str(ready) + ".blocked"))
        assert proc.poll() is None and not ready.exists()
    finally:
        holder.stop()
    _wait_ready(proc, ready)
    _release(proc, release)


def test_cleanup_covers_exit_exception_and_kill(tmp_path):
    normal = Held(tmp_path, mode="split", conversation="A", review=False)
    normal.stop()
    assert _split(tmp_path, "B", review=False) is True

    proc, ready, _release_path = _child(
        tmp_path, mode="split", conversation="A", review=True, behavior="raise"
    )
    _wait_ready(proc, ready)
    assert proc.wait(10) != 0
    assert _split(tmp_path, "C", review=True) is True

    killed = Held(tmp_path, mode="split", conversation="A", review=False)
    killed.kill()
    assert _split(tmp_path, "A", review=False) is True
    assert _old(tmp_path) is True


def test_failed_attempt_does_not_keep_or_steal_the_lock(tmp_path):
    holder = Held(tmp_path, mode="old")
    proc = None
    try:
        for _ in range(30):
            assert _split(tmp_path, "A", review=False) is False
            assert _split(tmp_path, "B", review=True) is False
        proc, ready, _release_path = _child(
            tmp_path, mode="split", conversation="C", review=True, behavior="exit", blocking=False
        )
        assert proc.wait(10) == 2 and not ready.exists()
        assert _old(tmp_path) is False
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(5)
        holder.stop()
    assert _old(tmp_path) is True
    assert _split(tmp_path, "A", review=True) is True


def test_old_lane_omitting_split_excludes_both_slots(tmp_path):
    holder = Held(tmp_path, mode="old")
    try:
        assert _split(tmp_path, "A", review=False) is False
        assert _split(tmp_path, "B", review=True) is False
    finally:
        holder.stop()
    assert _split(tmp_path, "A", review=False) is True


def test_one_live_split_slot_keeps_the_old_lane_out(tmp_path):
    interactive = Held(tmp_path, mode="split", conversation="A", review=False)
    review = None
    try:
        review = Held(tmp_path, mode="split", conversation="B", review=True)
        assert _old(tmp_path) is False
        interactive.stop()
        interactive = None
        assert _old(tmp_path) is False
    finally:
        if interactive is not None:
            interactive.stop()
        if review is not None:
            review.stop()
    assert _old(tmp_path) is True


def test_review_flag_on_unsplit_lane_adds_no_slot(tmp_path):
    holder = Held(tmp_path, mode="old")
    proc, ready, release = _child(
        tmp_path, mode="old", review=True, behavior="exit", blocking=False
    )
    try:
        code = proc.wait(10)
        assert code == 2 and not ready.exists()
        assert _old(tmp_path) is False
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(5)
        holder.stop()


def test_omitted_conversation_stays_exclusive_and_bad_ids_take_nothing(tmp_path):
    holder = Held(tmp_path, mode="split", conversation="A", review=False)
    try:
        bare = Lane(tmp_path, environment="dev", lead="cos", split=True)
        with bare.hold(blocking=False) as held:
            assert held is False
        with pytest.raises(ValueError):
            with bare.hold(blocking=False, conversation_id="A", review=1):
                pass
        with pytest.raises(ValueError):
            with bare.hold(blocking=False, conversation_id=" ", review=True):
                pass
        assert _split(tmp_path, "B", review=True) is True
    finally:
        holder.stop()
    bare_hold = Held(tmp_path, mode="split-bare")
    try:
        assert _split(tmp_path, "A", review=False) is False
        assert _split(tmp_path, "B", review=True) is False
        assert _old(tmp_path) is False
    finally:
        bare_hold.stop()
    with pytest.raises(ValueError):
        Lane(Path("relative-lane"), environment="dev", lead="cos", split=True)
    with pytest.raises(ValueError):
        Lane(tmp_path, environment="dev", lead="mc", split=True)


def test_another_environment_does_not_share_the_lock(tmp_path):
    holder = Held(tmp_path, mode="split", conversation="A", review=False)
    try:
        assert _split(tmp_path, "A", review=False, environment="staging") is True
        assert _split(tmp_path, "B", review=False) is True
        assert _split(tmp_path, "A", review=False) is False
        assert _old(tmp_path, environment="staging") is True
        assert _old(tmp_path) is False
    finally:
        holder.stop()
