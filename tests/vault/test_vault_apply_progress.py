"""``vault-apply`` keeps its embedding progress across attempts (7 Dec 2026). On 6 Dec one batch needed about 3.6 h of embedding against a 1 h
limit; every attempt was discarded whole, so it never finished. Synthetic and local, on the fixtures of ``test_vault_apply_meaning.py``."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from core.jobs import judge
from core.memory_backup import backup as B
from core.memory_index import chunker, indexer, store
from core.memory_index.embedder import PIN_DIGEST_FULL, SERVER_BATCH, request_timeout
from core.memory_sync import apply as A
from tests.memory_index.helpers import add_record, make_shelf
from tests.memory_index.test_indexer_resume import big_record, vectors_by_text
from tests.vault.test_vault_apply import ack, apply, cli, current, load, send, statuses, w  # noqa: F401
from tests.vault.test_vault_apply_meaning import Pinned, no_real_deadline, seed_slice, serving_index  # noqa: F401
from tests.vault.test_vault_index_containers import FakeDocker, runner as docker_runner

IDENTITY = "|".join((PIN_DIGEST_FULL, "768", str(chunker.CHUNKER_VERSION), str(chunker.EMBED_MAX_CHARS), "search_document: "))


class Stops(Pinned):
    """Embeds ``calls`` requests of 4 texts, then the step dies as a timed-out container does: no result, no cleanup of its own."""
    batch = 4

    def __init__(self, calls, code="index_runner_timeout"):
        super().__init__()
        self.left, self.code = calls, code

    def _embed(self, texts):
        if self.left == 0:
            raise B.BackupError(self.code)
        self.left -= 1
        return super()._embed(texts)


def progress(w):
    return w.vault.parent / "vault-work" / A.PROGRESS_DIR


@pytest.fixture
def m(w):  # noqa: F811
    """Production as it is: a meaning index is serving, and a big record waits in a batch."""
    assert seed_slice(w, Pinned())["complete"]
    assert apply(w, index_runner=A.HostRunner(Pinned()))["seed_promoted"]
    assert not progress(w).exists()
    w.big = big_record(w.mac)
    w.bid = send(w, [w.big])
    return w


def catching_up(w, emb):
    before = current(w)
    with pytest.raises(A.CatchingUp) as e:
        apply(w, index_runner=A.HostRunner(emb))
    assert current(w) == before and not (w.destdir / "sync" / "acks" / f"{w.bid}.json").exists()      # nothing switched, nothing acked
    assert [p.name for p in progress(w).parent.iterdir()] == [A.PROGRESS_DIR]                          # the build itself is discarded
    return e.value


def test_attempts_that_run_out_of_time_add_up_until_the_batch_is_applied(m):
    first, second, last = Stops(3), Stops(3), Pinned()
    assert (catching_up(m, first).embedded, A.saved_state(progress(m))[1]) == (12, 12)
    got = catching_up(m, second)
    assert (got.embedded, got.saved) == (12, 24)
    out = apply(m, index_runner=A.HostRunner(last))
    assert out["code"] == "ok" and out["index_kind"] == "meaning" and statuses(ack(m, m.bid)) == {m.big: "stored"}
    seen = first.seen + second.seen + last.seen
    assert len(seen) == len(set(seen)) > 24 and last.seen                                               # no text was embedded twice
    assert not progress(m).exists()                                                                     # gone once acked
    whole = m.tmp / "whole.sqlite"                                                                      # and the vectors are the same as one run's
    assert indexer.update(m.vault / "current" / "shelf", Pinned(), index_path=whole, min_free_bytes=None)["code"] == "ok"
    assert vectors_by_text(serving_index(m)) == vectors_by_text(whole)


def test_the_step_stops_itself_inside_its_budget(m, monkeypatch):
    clock = [0.0]

    class Slow(Pinned):
        batch = 4

        def _embed(self, texts):
            clock[0] += 100
            return super()._embed(texts)
    monkeypatch.setattr(indexer.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(A, "INDEX_BUDGET_S", 250)
    assert catching_up(m, Slow()).saved == 12
    monkeypatch.undo()
    assert A.INDEX_BUDGET_S + 2 * request_timeout(SERVER_BATCH) < A.INDEX_TIMEOUT_S                      # room to finish the batch in flight


def test_work_that_needs_no_embedding_is_not_stopped_by_the_budget(m, monkeypatch):
    """Stopping it would save nothing, so every attempt would stop at the same place."""
    clock = [0.0]
    monkeypatch.setattr(indexer.time, "monotonic", lambda: clock.__setitem__(0, clock[0] + 1000) or clock[0])
    emb = Pinned()
    index = m.tmp / "again.sqlite"
    index.write_bytes(serving_index(m).read_bytes())
    out = indexer.rebuild(m.vault / "current" / "shelf", emb, index_path=index, min_free_bytes=None, reuse_vectors=True, budget_s=250,
                          saved_path=m.tmp / "v.sqlite")
    assert out["code"] == "ok" and emb.seen == []


def test_no_progress_is_still_a_failure(m):
    catching_up(m, Stops(2))
    for code in ("index_runner_timeout", "index_runner_failed"):
        with pytest.raises(B.BackupError) as e:
            apply(m, index_runner=A.HostRunner(Stops(0, code)))
        assert e.value.code == code and not isinstance(e.value, A.CatchingUp)
    with pytest.raises(B.BackupError) as e:                                     # another failure keeps its own code even when vectors were saved
        apply(m, index_runner=A.HostRunner(Stops(1, "index_runner_failed")))
    assert e.value.code == "index_runner_failed" and A.saved_state(progress(m))[1] == 12


def test_a_crash_after_the_switch_leaves_nothing_behind_for_good(m):
    catching_up(m, Stops(2))

    def die(*_):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        apply(m, index_runner=A.HostRunner(Pinned()), hooks={"after_switch": die})
    assert progress(m).exists()
    again = Pinned()
    out = apply(m, index_runner=A.HostRunner(again))
    assert statuses(ack(m, m.bid)) == {m.big: "stored"} and not out["built"] and again.seen == [] and not progress(m).exists()


def test_a_rebuild_resumes_too(m, monkeypatch):
    """A new chunker version makes the whole index new work: the biggest case of all."""
    monkeypatch.setattr(chunker, "CHUNKER_VERSION", chunker.CHUNKER_VERSION + 1)
    first, last = Stops(3), Pinned()
    catching_up(m, first)
    saved = A.saved_state(progress(m))[1]
    out = apply(m, index_runner=A.HostRunner(last))
    assert out["index_seed"] and saved and not set(first.seen) & set(last.seen)


def test_small_records_stop_between_records_and_a_new_chunker_is_another_identity(tmp_path, monkeypatch):
    clock, shelf = [0.0], make_shelf(tmp_path)
    for i in range(6):
        add_record(shelf, "grok", f"g-{i}", [("human", f"question {i}"), ("assistant", f"answer {i}")])

    class Slow(Pinned):
        def _embed(self, texts):
            clock[0] += 100
            return super()._embed(texts)
    monkeypatch.setattr(indexer.time, "monotonic", lambda: clock[0])
    go = lambda name, emb, budget: indexer.update(shelf.root, emb, index_path=tmp_path / name, min_free_bytes=None, budget_s=budget,  # noqa: E731
                                                  saved_path=tmp_path / A.PROGRESS_NAME)
    first = Slow()
    assert go("one.sqlite", first, 250)["code"] == indexer.BUDGET_SPENT and first.calls == 3                 # each record fits one request
    before = A.saved_state(tmp_path)
    monkeypatch.setattr(chunker, "CHUNKER_VERSION", chunker.CHUNKER_VERSION + 1)
    assert "resumed_vectors" not in {k for k, v in go("two.sqlite", Pinned(), 9999).items() if v}
    assert A.saved_state(tmp_path)[0] != before[0]


def test_a_rebuild_stops_inside_its_budget(m, monkeypatch):
    clock = [0.0]

    class Slow(Pinned):
        batch = 4

        def _embed(self, texts):
            clock[0] += 100
            return super()._embed(texts)
    monkeypatch.setattr(chunker, "CHUNKER_VERSION", chunker.CHUNKER_VERSION + 1)
    monkeypatch.setattr(indexer.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(A, "INDEX_BUDGET_S", 250)
    assert catching_up(m, Slow()).saved


def test_a_seed_promotion_resumes_too(w):  # noqa: F811
    assert seed_slice(w, Pinned())["complete"]
    w.big = big_record(w.mac)
    w.bid = send(w, [w.big])
    first, last = Stops(3), Pinned()
    with pytest.raises(A.CatchingUp):
        apply(w, index_runner=A.HostRunner(first))
    assert apply(w, index_runner=A.HostRunner(last))["seed_promoted"] and not set(first.seen) & set(last.seen)
    assert not progress(w).exists()


def test_a_new_embedder_or_chunker_mid_way_starts_afresh_and_still_counts_as_progress(m):
    catching_up(m, Stops(4))
    con = sqlite3.connect(progress(m) / A.PROGRESS_NAME)
    con.execute("UPDATE identity SET value='an older image'")
    con.commit()
    con.close()
    got = catching_up(m, Stops(1))
    assert (got.embedded, got.saved) == (4, 4)


def test_a_later_batch_that_cannot_be_read_is_named_and_a_transient_stop_keeps_the_progress(m, monkeypatch):
    real = A.BT.fetch_ciphertext
    later = send(m, [m.ids["a"]])

    def fetch(d, bid, *a):
        if bid in blocked:
            raise B.BackupError("download_failed")
        return real(d, bid, *a)
    monkeypatch.setattr(A.BT, "fetch_ciphertext", fetch)
    blocked = {later}
    assert catching_up(m, Stops(2)).transient == "download_failed"
    blocked = {later, m.bid}
    assert apply(m, index_runner=A.HostRunner(Pinned()))["code"] == "download_failed" and A.saved_state(progress(m))[1] == 8


def test_a_symlink_in_place_of_the_folder_is_refused(m):
    progress(m).symlink_to(m.tmp)
    with pytest.raises(B.BackupError) as e:
        apply(m, index_runner=A.HostRunner(Pinned()))
    assert e.value.code == "progress_unsafe"


# ── the file itself ──
def test_saved_vectors_are_never_used_across_embedders_and_damage_only_costs_time(tmp_path):
    path, good = tmp_path / "v.sqlite", b"\0" * (4 * store.DIMS)
    s = store.SavedVectors(path, "one")
    s.put({"a": good, "short": b"xx"})
    assert s.get(["a", "short", "b"]) == {"a": good}                            # a vector of the wrong size is not a vector
    s.close()
    assert oct(path.stat().st_mode & 0o777) == "0o600" and A.saved_state(tmp_path) == (None, 0)
    same = store.SavedVectors(path, "one"); assert same.get(["a"]); same.close()
    other = store.SavedVectors(path, "two"); assert other.get(["a"]) == {}; other.put({"b": good}); other.close()
    path.write_bytes(b"not a database" * 100)
    fresh = store.SavedVectors(path, "two"); assert fresh.get(["b"]) == {}; fresh.put({"c": good}); assert fresh.get(["c"]); fresh.close()
    off = store.SavedVectors(tmp_path / "missing" / "v.sqlite", "two")          # nowhere to write: off, and indexing goes on
    off.put({"c": good}); assert off.get(["c"]) == {}; off.close()


def test_the_identity_covers_everything_that_shapes_a_vector(m):
    catching_up(m, Stops(1))
    con = sqlite3.connect(progress(m) / A.PROGRESS_NAME)
    assert con.execute("SELECT value FROM identity").fetchall() == [(IDENTITY,)]
    con.close()


# ── the image ──
def test_the_docker_step_names_the_folder_without_a_flag_an_older_image_would_refuse(tmp_path):
    build, keep = tmp_path / "s" / "build", tmp_path / "keep"
    build.mkdir(parents=True)
    r = docker_runner(FakeDocker())
    plain = r.argv(build, tmp_path / "o", False, meaning=True, name="n")
    argv = r.argv(build, tmp_path / "o", False, meaning=True, name="n", progress=keep)
    added = ["-e", f"{A.BUDGET_ENV}={A.INDEX_BUDGET_S}", "-e", f"{A.PROGRESS_ENV}=/progress/{A.PROGRESS_NAME}", "-v", f"{keep}:/progress"]
    assert [x for x in argv if x not in added] == [x for x in plain if x not in added]
    assert all(x in argv for x in added) and argv[argv.index(r.image):] == plain[plain.index(r.image):]   # the command itself is unchanged
    assert str(keep) not in " ".join(r.argv(build, tmp_path / "o", False, name="n", progress=keep))         # never for a keyword step


def test_a_real_run_through_docker_passes_the_folder_clears_orphans_and_reports_progress(m):
    """The production path: ``run_apply`` -> ``DockerRunner.index`` -> the image. The fake image saves a batch, then runs out of budget."""
    orphan = A.INDEX_CONTAINER_PREFIX + "0123456789ab"

    class Image(FakeDocker):
        def __call__(self, argv, **kw):
            if argv[1] != "run":
                return super().__call__(argv, **kw)
            assert orphan not in self.containers and kw["timeout"] == A.INDEX_TIMEOUT_S
            assert f"{progress(m)}:/progress" in argv and f"{A.PROGRESS_ENV}=/progress/{A.PROGRESS_NAME}" in argv
            assert f"{A.BUDGET_ENV}={A.INDEX_BUDGET_S}" in argv
            s = store.SavedVectors(progress(m) / A.PROGRESS_NAME, IDENTITY)
            s.put({f"h{i}": b"\0" * (4 * store.DIMS) for i in range(3)})
            s.close()
            return subprocess.CompletedProcess(argv, 1, stdout='{"protocol": 1, "code": "budget_spent"}\n', stderr="")
    docker = Image(containers={orphan, "minimoi-portal"})
    with pytest.raises(A.CatchingUp) as e:
        apply(m, index_runner=docker_runner(docker))
    assert e.value.saved == 3 and docker.containers == {"minimoi-portal"}


def test_the_index_step_takes_the_folder_and_budget_from_the_environment(tmp_path, monkeypatch, capsys):
    va, seen = load("vault_apply"), {}
    (tmp_path / "only.json").write_text("[]")
    monkeypatch.setattr(va.apply, "index_step", lambda *a, **k: seen.update(k) or {"protocol": 1, "code": "ok"})
    base = ["index-step", "--shelf", str(tmp_path), "--index", str(tmp_path / "i"), "--only-file", str(tmp_path / "only.json")]
    url = ["--embedder-url", "http://vault-embedder:11434"]
    assert va.main(base + url) == 0 and seen["saved_path"] is None and seen["budget_s"] is None
    monkeypatch.setenv(A.PROGRESS_ENV, "/progress/vectors.sqlite")
    monkeypatch.setenv(A.BUDGET_ENV, "2700")
    assert va.main(base + url) == 0 and str(seen["saved_path"]) == "/progress/vectors.sqlite" and seen["budget_s"] == 2700
    assert va.main(base + url + ["--budget-s", "60"]) == 0 and seen["budget_s"] == 60                      # an explicit budget wins
    assert va.main(base) == 0 and seen["saved_path"] is None and seen["budget_s"] is None                  # a keyword step ignores both


# ── what the owner sees ──
def test_catching_up_is_not_a_failure_but_the_vault_falling_behind_still_alerts(m, monkeypatch, capsys):
    va, jobs, sent = load("vault_apply"), m.tmp / "jobs", []
    jobs.mkdir(mode=0o700)
    monkeypatch.setattr(va.alert, "send", lambda text: sent.append(text) or "sent")
    run = lambda emb: (monkeypatch.setattr(va.apply, "make_index_runner", lambda *a, **k: A.HostRunner(emb)),  # noqa: E731
                       va.main(cli(m, jobs) + ["--index-runner", "host", "run", "--execute"]))[1]
    status = lambda: json.loads((jobs / "vault-apply.json").read_text())                                    # noqa: E731
    def last_success(ago):
        doc = status()
        then = (datetime.now(timezone.utc) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
        (jobs / "vault-apply.json").write_text(json.dumps({**doc, "last_success_at": then}))
        return then
    aside = m.destdir / "sync" / "batches"
    aside.rename(m.tmp / "aside")
    assert run(Pinned()) == 0                                                                              # a good run first
    (m.tmp / "aside").rename(aside)
    good = last_success(timedelta(hours=1))
    assert run(Stops(2)) == 0
    doc = status()
    assert doc["state"] == "warn" and doc["last_success_at"] == good and doc["results"]["saved_chunks"] == "8" and sent == []
    job, now = va.job_definition(), datetime.now(timezone.utc)
    behind = judge.judge(job, doc, now + timedelta(seconds=job.missed_after_s))
    assert (behind.state, behind.code, behind.key) == ("red", "missed", good)
    behind_now = lambda: va._behind({"vault_root": str(m.vault)}, job, status(), datetime.now(timezone.utc))   # noqa: E731
    # Hours behind: the job says so itself, once, whatever the watchdog already reported; an undelivered message is tried again.
    last_success(timedelta(hours=5))
    monkeypatch.setattr(va.alert, "send", lambda text: "not_sent")
    assert run(Stops(1)) == 0 and status()["alert"] == "not_sent"
    monkeypatch.setattr(va.alert, "send", lambda text: sent.append(text) or "sent")
    assert run(Stops(1)) == 0 and status()["alert"] == "sent" and len(sent) == 1 and "5 h behind" in sent[0]
    assert run(Stops(1)) == 0 and len(sent) == 1
    mark = progress(m) / va.BEHIND_MARK
    for age, told in ((timedelta(hours=23), 1), (timedelta(hours=25), 2), (timedelta(hours=-5), 3)):       # daily; a future mark is no mark
        mark.write_text((datetime.now(timezone.utc) - age).strftime("%Y-%m-%dT%H:%M:%SZ"))
        assert behind_now() == ("not_needed" if told == 1 else "sent") and len(sent) == told
    mark.unlink()
    mark.mkdir()                                                                                            # the mark cannot be written: still "sent"
    assert behind_now() == "sent" and len(sent) == 4
    mark.rmdir()
    sent[1:] = []
    assert run(Stops(0)) == 1 and status()["state"] == "failed" and len(sent) == 2                          # no progress: a failure, as before
    assert run(Pinned()) == 0 and status()["state"] == "ok" and not progress(m).exists()
    assert os.path.exists(m.destdir / "sync" / "acks" / f"{m.bid}.json")
