"""core/memory_sync/batch_lock.py: the three 2-hourly Mac jobs wait their turn instead of skipping the round (#848)."""
from __future__ import annotations

import fcntl
import importlib
import os
import sys
from pathlib import Path

import pytest

from core.memory_sync import batch_lock, cos_pull, mc_pull, sync

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def held(tmp_path):
    """(the lock as another job holds it, our own handle on it)"""
    fds = [os.open(tmp_path / "vault-batch.lock", os.O_CREAT | os.O_RDWR, 0o600) for _ in range(2)]
    fcntl.flock(fds[0], fcntl.LOCK_EX)
    yield fds
    for fd in fds:
        os.close(fd)


def test_it_waits_until_the_other_job_is_done(held):
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        if len(slept) == 3:
            fcntl.flock(held[0], fcntl.LOCK_UN)

    assert batch_lock.acquire(held[1], 600, sleep=sleep, clock=lambda: sum(slept)) and len(slept) == 3
    with pytest.raises(BlockingIOError):
        fcntl.flock(held[0], fcntl.LOCK_EX | fcntl.LOCK_NB)                 # really ours now


def test_it_gives_up_after_the_wait_and_never_waits_unasked(held):
    slept = []
    assert not batch_lock.acquire(held[1], 600, sleep=slept.append, clock=lambda: sum(slept)) and sum(slept) == 600
    slept.clear()
    assert not batch_lock.acquire(held[1], sleep=slept.append) and slept == []


@pytest.mark.parametrize("script, module, run, extra", [
    ("vault_sync", sync, "run_sync", ["--recipient", "age1" + "q" * 58]),
    ("vault_mc_pull", mc_pull, "run_pull", ["--identity", "keychain:example/age-identity"]),
    ("vault_cos_pull", cos_pull, "run_pull", ["--identity", "keychain:example/age-identity"])])
def test_each_scheduled_job_asks_for_the_wait(script, module, run, extra, monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(REPO / "scripts/vault"))
    seen = {}
    monkeypatch.setattr(module, run, lambda **kw: seen.update(kw) or {"exit": 0, "state": None, "results": {}, "summary": "x", "hash_misses": 0})
    cli = importlib.import_module(script)
    options, action = ["--dest", str(tmp_path), "--jobs-root", str(tmp_path), *extra], ["run", "--execute"]
    assert cli.main([*options, *action] if script == "vault_sync" else [*action, *options]) == 0
    assert seen["lock_wait_s"] == batch_lock.WAIT_S == 600 and seen["take_lock"]
    sys.modules.pop(script, None)


def test_the_chief_of_staff_pull_passes_the_wait_on(monkeypatch):
    seen = {}
    monkeypatch.setattr(mc_pull, "run_pull", lambda **kw: seen.update(kw))
    cos_pull.run_pull(dest="d", identity_spec="i", age_bin="a", expect_age="v", jobs_root="j", lock_wait_s=7)
    assert seen["lock_wait_s"] == 7
