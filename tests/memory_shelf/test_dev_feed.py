import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.memory_shelf import cos
from core.memory_index import search, policy
from scripts.memory.dev_feed import run

CID = "cosc-0123456789abcdef01234567"
TID = "t-0123456789abcdef"
AT = "2026-11-05T06:00:00Z"


def source(tmp_path, private=False):
    root = tmp_path / "history"
    (root / "conversations").mkdir(parents=True)
    (root / "turns").mkdir()
    meta = {"schema": "minimoi.cos.conversation/1", "conversation_id": CID, "private": private,
            "environment": "dev", "data_scope": "personal", "created_at": AT}
    (root / "conversations" / (CID + ".json")).write_text(json.dumps(meta))
    row = {"schema": "minimoi.cos.turn/1", "conversation_id": CID, "turn_id": TID,
           "seq": 1, "status": "pending", "user_text": "Remember the amber otter rendezvous",
           "reply_text": None, "created_at": AT}
    turns = root / "turns" / (CID + ".jsonl")
    turns.write_text(json.dumps(row) + "\n")
    return root, turns, row


def mc_export(root):
    root.mkdir()
    doc = {"schema": "minimoi.mc-conversation/1", "instance": "dev", "conversation_id": "c-0123456789ab",
           "source_id": "dev:c-0123456789ab", "archived": False, "legacy": False, "created_at": AT,
           "updated_at": AT, "turns": [{"note_id": 1, "created_at": AT, "author_kind": "owner",
                                       "text": "Please arrange the blue heron meeting", "who": "robert", "label": "Robert"}]}
    (root / "dev--c-0123456789ab.json").write_text(json.dumps(doc))
    manifest(root)


def manifest(root):
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.glob("dev--*.json")}
    (root / "feed-export.json").write_text(json.dumps({"schema": "minimoi.dev-mc-export/1", "status": "ok",
        "completed_at": datetime.now(timezone.utc).isoformat(), "files": files}))


class NoModel:
    def release(self):
        pass
    def check_pin(self):
        raise AssertionError("no model calls permitted")


def test_chat_to_retrieval_and_new_edition(tmp_path):
    root, turns, row = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    args = dict(cos_root=root, mc_root=mc_root, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    first = run(**args)
    assert first["state"] == "ok", first
    again = run(**args)
    assert {r["outcome"] for r in again["receipts"]} == {"unchanged"}
    answered = dict(row, reply_text="The amber otter rendezvous is on Friday", status="answered", answered_at=AT)
    with turns.open("a") as f:
        f.write(json.dumps(answered) + "\n")
    after = run(**args)
    assert after["state"] == "ok", after
    assert "edition-added" in {r["outcome"] for r in after["receipts"]}
    result = search.search("amber otter", shelf_root=args["shelf_root"], index_path=args["index_path"],
                           embedder=NoModel(), caller=policy.Caller(tier="all", scopes=("robert",)))
    assert result["keyword"]
    assert not result["unresolved"]
    denied = search.search("amber otter", shelf_root=args["shelf_root"], index_path=args["index_path"],
                           embedder=NoModel(), caller=policy.Caller(tier="all", scopes=("mandate:other",)))
    assert not denied["keyword"]
    # The deployed API's authentication + freshness gate uses the same index.
    from scripts.memory.dev_ask import app_for
    from core.memory_ask.identity import add_agent
    token = add_agent(tmp_path / "memory-ask/agents.json", "cos", tiers=("curated", "all"))
    # app_for expects the standard deployment folder names.
    (tmp_path / "memory").symlink_to(args["shelf_root"], target_is_directory=True)
    (tmp_path / "memory-index").symlink_to(args["index_path"].parent, target_is_directory=True)
    client = app_for(tmp_path).test_client()
    response = client.post("/v1/ask", json={"query": "amber otter", "include_raw": True},
                           headers={"Authorization": "Bearer " + token})
    assert response.status_code == 200, response.json
    assert response.json["keyword"]


def test_private_not_read(tmp_path):
    root, turns, _ = source(tmp_path, private=True)
    turns.unlink()
    with pytest.raises(cos.Refused, match="private"):
        cos.read(root, CID)


def test_partial_journal_and_link_refused(tmp_path):
    root, turns, _ = source(tmp_path)
    turns.write_bytes(turns.read_bytes() + b'{"unfinished":')
    with pytest.raises(cos.Refused, match="partial_journal"):
        cos.read(root, CID)
    turns.unlink()
    turns.symlink_to(tmp_path / "other")
    with pytest.raises(OSError):
        cos.read(root, CID)


def test_missing_sources_cannot_be_healthy(tmp_path):
    report = run(cos_root=tmp_path / "missing", mc_root=tmp_path / "absent", shelf_root=tmp_path / "shelf",
                 index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    assert report["state"] == "failed"
    assert report["errors"]["cos_missing"]
    assert report["errors"]["mc_missing"]


def test_withdrawn_and_stale_sources_leave_retrieval(tmp_path):
    root, turns, row = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    args = dict(cos_root=root, mc_root=mc_root, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    assert run(**args)["state"] == "ok"
    meta_path = root / "conversations" / (CID + ".json")
    meta = json.loads(meta_path.read_text())
    meta["private"] = True
    meta_path.write_text(json.dumps(meta))
    assert run(**args)["state"] == "ok"
    result = search.search("amber otter", shelf_root=args["shelf_root"], index_path=args["index_path"],
                           embedder=NoModel(), caller=policy.Caller(tier="all", scopes=("robert",)))
    assert not result["keyword"]
    receipt_path = mc_root / "feed-export.json"
    receipt = json.loads(receipt_path.read_text())
    receipt["completed_at"] = "2020-01-01T00:00:00Z"
    receipt_path.write_text(json.dumps(receipt))
    assert run(**args)["state"] == "failed"
    result = search.search("blue heron", shelf_root=args["shelf_root"], index_path=args["index_path"],
                           embedder=NoModel(), caller=policy.Caller(tier="all", scopes=("robert",)))
    assert not result["keyword"]


def test_source_links_and_journal_rollback(tmp_path):
    root, turns, row = source(tmp_path)
    row.update(context_ref={"task_id": "task-123"}, commitment_receipts=[{"receipt_id": "r-456"}],
               picture_revision="p-789", channel="portal")
    turns.write_text(json.dumps(row) + "\n")
    parsed, _ = cos.read(root, CID)
    evidence = json.loads(parsed.notes[0]["text"])
    assert evidence["context_ref"] == row["context_ref"]
    assert evidence["commitment_receipts"] == row["commitment_receipts"]
    turns.write_text("")
    with pytest.raises(cos.Refused, match="journal_rewritten"):
        cos.read(root, CID, checkpoint=parsed.manifest["cos_journal_checkpoint"])


def test_new_empty_conversation(tmp_path):
    root, turns, _ = source(tmp_path)
    turns.unlink()
    parsed, _ = cos.read(root, CID)
    assert not parsed.turns


def test_overlapping_run_cannot_replace_active_status(tmp_path):
    import fcntl
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    active = jobs / "dev-memory-feed.json"
    active.write_bytes(b'{"active_run":"unchanged"}')
    with (jobs / ".dev-memory-feed.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report = run(cos_root=tmp_path / "cos", mc_root=tmp_path / "mc", shelf_root=tmp_path / "shelf",
                     index_path=tmp_path / "index/memory.sqlite", jobs_root=jobs, min_free=0)
    assert report == {"state": "busy"}
    assert active.read_bytes() == b'{"active_run":"unchanged"}'
    assert not (tmp_path / "shelf").exists()


def test_good_old_records_cannot_mask_missing_new_index_row(tmp_path, monkeypatch):
    from scripts.memory import dev_feed
    from core.memory_index import store
    root, _, _ = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    original = dev_feed.indexer.update
    def lose_cos(*args, **kwargs):
        result = original(*args, **kwargs)
        con = store.connect(kwargs["index_path"], keyword_only=True)
        try:
            rid = con.execute("SELECT record_id FROM records WHERE provider='minimoi-cos'").fetchone()[0]
            store.delete_record_chunks(con, rid, vectors=False)
            con.execute("DELETE FROM records WHERE record_id=?", (rid,))
            con.commit()
        finally:
            con.close()
        return result
    monkeypatch.setattr(dev_feed.indexer, "update", lose_cos)
    report = run(cos_root=root, mc_root=mc_root, shelf_root=tmp_path / "shelf",
                 index_path=tmp_path / "index/memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    assert report["verification"]["chunks"] > 0  # MC still looks fine in isolation
    assert report["state"] == "failed"
    assert report["errors"]["receipt_not_indexed"] == 1


def test_platform_only_evidence_is_saved_but_not_owner_dialogue(tmp_path):
    root, _, _ = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    path = mc_root / "dev--c-0123456789ab.json"
    doc = json.loads(path.read_text())
    doc["turns"][0].update(author_kind="platform", who="platform", text="Synthetic platform receipt only")
    path.write_text(json.dumps(doc))
    manifest(mc_root)
    report = run(cos_root=root, mc_root=mc_root, shelf_root=tmp_path / "shelf",
                 index_path=tmp_path / "index/memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    assert report["state"] == "ok", report
    assert report["counts"]["mc_evidence_only"] == 1
    receipt = next(r for r in report["receipts"] if r["source"].startswith("minimoi-mc:"))
    assert receipt["record_id"] and receipt["dialogue_expected"] is False
    result = search.search("Synthetic platform receipt only", shelf_root=tmp_path / "shelf",
                           index_path=tmp_path / "index/memory.sqlite", embedder=NoModel(),
                           caller=policy.Caller(tier="all", scopes=("robert",)))
    assert not result["keyword"]


@pytest.mark.parametrize("limited", [False, True], ids=["default-rules", "restricted-rules"])
def test_mc_index_is_published_under_the_access_rules_and_served_by_the_mc_profile(tmp_path, monkeypatch, limited):
    """#594: the feed also publishes MC's own index; dev_ask's MC profile serves only that index. The default rules limit nothing
    (the owner, 7 Dec 2026); the restricted rules keep CoS's conversations and career turns out."""
    from core.memory_index import career_filter
    if limited:
        monkeypatch.setattr(career_filter, "DEFAULT_RULES", career_filter.DEFAULT_RULES.with_name("career_filter.restricted.json"))
    root, turns, row = source(tmp_path)
    career = dict(row, seq=2, turn_id="t-0123456789abcdee", user_text="Rewrite my resume for the recruiter call",
                  reply_text="Here is a tighter resume summary", status="answered", answered_at=AT)
    with turns.open("a") as f:
        f.write(json.dumps(career) + "\n")
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    export = mc_root / "dev--c-0123456789ab.json"
    doc = json.loads(export.read_text())
    doc["turns"] += [{"note_id": 2, "created_at": AT, "author_kind": "owner", "who": "robert", "label": "Robert",
                      "text": "Neighbour turn, dropped with the next one"},
                     {"note_id": 3, "created_at": AT, "author_kind": "owner", "who": "robert", "label": "Robert",
                      "text": "Also, the cover letter for the hiring manager needs a pass"},
                     {"note_id": 4, "created_at": AT, "author_kind": "owner", "who": "robert", "label": "Robert",
                      "text": "Unrelated aside about sourdough"},
                     {"note_id": 5, "created_at": AT, "author_kind": "owner", "who": "robert", "label": "Robert",
                      "text": "Then wire the green kestrel gauge into health"}]
    export.write_text(json.dumps(doc))
    manifest(mc_root)
    data = tmp_path / "vault"
    args = dict(cos_root=root, mc_root=mc_root, shelf_root=data / "memory", index_path=data / "memory-index" / "memory.sqlite",
                jobs_root=data / "jobs", min_free=0, mc_index_path=data / "memory-index" / "memory-mc.sqlite")
    report = run(**args)
    assert report["state"] == "ok" and report["mc_index"]["code"] == "ok", report
    caller = policy.Caller(tier="all", scopes=("robert",))
    def hits(index, q):
        return search.search(q, shelf_root=args["shelf_root"], index_path=index, embedder=NoModel(), caller=caller)["keyword"]
    assert hits(args["index_path"], "recruiter") and hits(args["index_path"], "amber otter")   # CoS's index: unchanged
    assert hits(args["index_path"], "cover letter")
    for q in ("recruiter", "amber otter", "cover letter"):                         # CoS's conversations, and a career turn in MC's own
        assert bool(hits(args["mc_index_path"], q)) is not limited, q
    assert hits(args["mc_index_path"], "blue heron meeting")                       # everything else, either way
    assert hits(args["mc_index_path"], "green kestrel gauge")
    from scripts.memory.dev_ask import app_for
    from core.memory_ask.identity import add_agent
    token = add_agent(data / "memory-ask" / "agents-mc.json", "mc", tiers=("curated", "all"))
    client = app_for(data, "mc").test_client()
    answer = client.post("/v1/ask", json={"query": "blue heron", "include_raw": True},
                         headers={"Authorization": f"Bearer {token}"})
    assert answer.status_code == 200 and answer.get_json()["keyword"]


def test_ask_keeps_answering_from_the_published_index_while_a_feed_run_is_in_progress(tmp_path):
    """Dev, 14 Nov: a /v1/ask during the feed's rebuild got 503. The indexes are swapped in whole, so the last good run's
    files stay servable while the next run works; a stale last success still refuses."""
    from datetime import timedelta
    from core.jobs import status
    from scripts.memory import dev_feed
    from scripts.memory.dev_ask import app_for
    from core.memory_ask.identity import add_agent
    root, _, _ = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    data = tmp_path / "vault"
    assert run(cos_root=root, mc_root=mc_root, shelf_root=data / "memory", index_path=data / "memory-index" / "memory.sqlite",
               jobs_root=data / "jobs", min_free=0)["state"] == "ok"
    token = add_agent(data / "memory-ask" / "agents.json", "cos", tiers=("curated", "all"))
    client = app_for(data).test_client()
    ask = lambda: client.post("/v1/ask", json={"query": "blue heron", "include_raw": True},
                              headers={"Authorization": f"Bearer {token}"})
    assert ask().status_code == 200
    now = datetime.now(timezone.utc)
    status.start_run(data / "jobs", dev_feed.JOB, "r" * 24, now)            # the next run starts: state "running"
    answer = ask()
    assert answer.status_code == 200 and answer.get_json()["keyword"]
    doc = status.read_status(data / "jobs", "dev-memory-feed.json", "dev-memory-feed")
    stale = status.build(job_id=doc["job_id"], host=doc["host"], run_id=doc["run_id"], state="running",
                         started_at=now, summary="run in progress", last_success_at=now - timedelta(hours=1))
    status.write_status(data / "jobs", "dev-memory-feed.json", stale)
    refused = ask()
    assert refused.status_code == 503 and refused.get_json() == {"error": "feed_not_ready"}


def test_with_the_embedder_dev_builds_meaning_indexes_and_never_re_embeds_unchanged_text(tmp_path):
    """#660 on Dev: the feed builds meaning indexes for CoS and MC; each 5-minute run borrows the last published index's
    vectors, so unchanged text is never embedded again; under the default rules MC's index holds CoS's turns too."""
    from core.memory_index.embedder import PIN_DIGEST_FULL
    from tests.memory_index.helpers import FakeEmbedder

    class Recording(FakeEmbedder):
        def __init__(self):
            super().__init__(digest=PIN_DIGEST_FULL)
            self.seen = []

        def _embed(self, texts):
            self.seen.extend(texts)
            return super()._embed(texts)

    root, turns, row = source(tmp_path)
    career = dict(row, seq=2, turn_id="t-0123456789abcdee", user_text="Rewrite my resume for the recruiter call",
                  reply_text="Here is a tighter resume summary", status="answered", answered_at=AT)
    with turns.open("a") as f:
        f.write(json.dumps(career) + "\n")
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    data = tmp_path / "vault"
    args = dict(cos_root=root, mc_root=mc_root, shelf_root=data / "memory", index_path=data / "memory-index" / "memory.sqlite",
                jobs_root=data / "jobs", min_free=0, mc_index_path=data / "memory-index" / "memory-mc.sqlite")
    first_emb = Recording()
    report = run(**args, embedder=first_emb)
    assert report["meaning_seed"]["code"] == "ok"                       # a small shelf: the seed completes in the first slice
    assert report["state"] == "ok" and report["mc_index"]["code"] == "ok" and report["mc_index"]["kind"] == "meaning", report
    assert report["mc_index"]["embedded_chunks"] == 0                    # MC borrowed every kept vector from the full index
    assert first_emb.seen
    second = Recording()
    assert run(**args, embedder=second)["state"] == "ok"
    assert second.seen == []                                              # nothing new: nothing embedded
    caller = policy.Caller(tier="all", scopes=("robert",))
    meaning = search.search("Please arrange the blue heron meeting", shelf_root=args["shelf_root"], index_path=args["mc_index_path"],
                            embedder=Recording(), caller=caller)
    assert meaning["status"]["meaning"] == "ok" and meaning["meaning"]
    assert any(h["chair"] == "CoS" for h in meaning["meaning"])


def test_an_unfinished_meaning_seed_keeps_dev_keyword_only_and_resumes(tmp_path, monkeypatch):
    """#660: while the seed slice runs out of time, the published indexes stay keyword-only and the feed stays healthy; the
    next run resumes the seed (nothing embedded twice) and only then turns meaning."""
    from core.memory_index import indexer
    from core.memory_index.embedder import PIN_DIGEST_FULL
    from scripts.memory import dev_feed
    from tests.memory_index.helpers import FakeEmbedder
    root, turns, row = source(tmp_path)
    mc_root = tmp_path / "mc"
    mc_export(mc_root)
    data = tmp_path / "vault"
    args = dict(cos_root=root, mc_root=mc_root, shelf_root=data / "memory", index_path=data / "memory-index" / "memory.sqlite",
                jobs_root=data / "jobs", min_free=0, mc_index_path=data / "memory-index" / "memory-mc.sqlite")
    monkeypatch.setattr(dev_feed, "SEED_BUDGET_S", 0)                    # no time at all: the slice ends before any record
    first = run(**args, embedder=FakeEmbedder(digest=PIN_DIGEST_FULL))
    assert first["state"] == "ok" and first["meaning_seed"]["code"] == indexer.BUDGET_SPENT
    assert first["mc_index"].get("kind") == "keyword"
    monkeypatch.setattr(dev_feed, "SEED_BUDGET_S", 150)
    second = run(**args, embedder=FakeEmbedder(digest=PIN_DIGEST_FULL))
    assert second["state"] == "ok" and second["meaning_seed"]["code"] == "ok" and second["mc_index"]["kind"] == "meaning"


def test_dev_archive_and_inventory_agree_at_capacity(tmp_path, monkeypatch):
    import io
    import tarfile
    from scripts.memory import dev_feed
    from scripts.vault import dev_cycle

    assert dev_feed.MAX_FILES == dev_cycle.MAX_FILES == 4000
    # Exercise the real boundary without thousands of disk writes.
    archive = tmp_path / "export.tar"
    with tarfile.open(archive, "w") as tar:
        for i in range(dev_cycle.MAX_FILES):
            tar.addfile(tarfile.TarInfo(f"dev--c-{i:012x}.json"))
        receipt = json.dumps({"status": "ok", "counts": {"exported": dev_cycle.MAX_FILES}}).encode()
        info = tarfile.TarInfo("EXPORT.json")
        info.size = len(receipt)
        tar.addfile(info, io.BytesIO(receipt))
    monkeypatch.setattr(Path, "write_bytes", lambda self, raw: pytest.fail("unexpected content") if raw else 0)
    dev_cycle.unpack(archive, tmp_path)
    assert len(dev_feed.mc_inventory(tmp_path)) == dev_feed.MAX_FILES
    monkeypatch.setattr(dev_cycle, "MAX_FILES", 3999)
    monkeypatch.setattr(dev_feed, "MAX_FILES", 3999)
    with pytest.raises(ValueError, match="export_limit"):
        dev_cycle.unpack(archive, tmp_path)
    with pytest.raises(cos.Refused, match="export_inventory"):
        dev_feed.mc_inventory(tmp_path)


@pytest.mark.parametrize("embedded,elapsed,ok", [(False, 241, False), (True, 241, True), (True, 601, False)])
def test_dev_admission_budget(tmp_path, monkeypatch, embedded, elapsed, ok):
    from types import SimpleNamespace
    from scripts.memory import dev_feed
    from core.memory_index.embedder import PIN_DIGEST_FULL
    from tests.memory_index.helpers import FakeEmbedder

    root, _, _ = source(tmp_path)
    mc_export(tmp_path / "mc")
    args = dict(cos_root=root, mc_root=tmp_path / "mc", shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0,
                mc_index_path=tmp_path / "index" / "mc.sqlite")
    assert run(**args)["state"] == "ok"
    paths = [args["index_path"], args["mc_index_path"]]
    assert all(p.exists() for p in paths)
    meta = root / "conversations" / (CID + ".json")
    meta.write_text(json.dumps(dict(json.loads(meta.read_text()), private=True)))
    ticks = iter([0, 1, elapsed])
    monkeypatch.setattr(dev_feed, "time", SimpleNamespace(monotonic=lambda: next(ticks), time=dev_feed.time.time))
    result = run(**args, embedder=FakeEmbedder(digest=PIN_DIGEST_FULL) if embedded else None)
    if ok:
        assert result["state"] == result["mc_index"]["code"] == "ok"
    else:
        assert result["state"] == "failed" and result["errors"]["run_deadline"] == 1
        assert result["counts"]["cos_private"] == 1
        assert all(not p.exists() and p.with_name("." + p.name + ".withdrawn").exists() for p in paths)
        monkeypatch.undo()
        assert run(**args)["state"] == "ok"
        for path in paths:
            hits = search.search("amber otter", shelf_root=args["shelf_root"], index_path=path,
                                 embedder=NoModel(), caller=policy.Caller(tier="all", scopes=("robert",)))
            assert not hits["keyword"]


@pytest.mark.parametrize("damage", ["older_source", "edition", "body", "missing", "main_missing", "invalid_main"])
def test_dev_feed_refuses_unsubstantiated_receipts_and_recovers(tmp_path, damage):
    from core.memory_shelf.shelf import Shelf

    root, _, _ = source(tmp_path)
    mc = tmp_path / "mc"
    mc_export(mc)
    args = dict(cos_root=root, mc_root=mc, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0,
                mc_index_path=tmp_path / "index" / "memory-mc.sqlite")
    path = next(mc.glob("dev--*.json"))
    original = path.read_bytes()
    assert run(**args)["state"] == "ok"
    doc = json.loads(original)
    doc["turns"][0]["text"] += "!"
    path.write_text(json.dumps(doc))
    manifest(mc)
    second = run(**args)
    assert second["state"] == "ok"
    current = next(r for r in second["receipts"] if r["source"].startswith("minimoi-mc:"))
    shelf = Shelf(args["shelf_root"])
    main = shelf.main_path(shelf.index()[current["source"]])
    editions = sorted((main.parent / "editions").glob("*.jsonl"))
    assert len(editions) == 2
    target = path if damage == "older_source" else main if damage in ("body", "main_missing", "invalid_main") else editions[-1]
    saved = target.read_bytes()
    if damage in ("missing", "main_missing"):
        target.unlink()
    elif damage == "invalid_main":
        target.write_bytes(b"!")
    else:
        target.write_bytes(original if damage == "older_source" else saved + b"!")
    manifest(mc)
    failed = run(**args)
    assert failed["state"] == "failed" and failed["errors"].get("receipt_mismatch") == 1
    assert all(r["source"] != current["source"] for r in failed["receipts"])
    assert all(not args[k].exists() for k in ("index_path", "mc_index_path"))
    retry = run(**args)
    assert retry["state"] == "failed" and retry["errors"].get("receipt_mismatch") == 1
    target.write_bytes(saved)
    manifest(mc)
    recovered = run(**args)
    assert recovered["state"] == recovered["mc_index"]["code"] == "ok"
    assert sorted((main.parent / "editions").glob("*.jsonl")) == editions
    assert any(r["record_id"] == current["record_id"] and r["edition_hash"] == current["edition_hash"]
               for r in recovered["receipts"])


def test_verified_replay_preserves_catalogue_and_ledgers_every_source(tmp_path, monkeypatch):
    from core.memory_shelf import fsio
    from core.memory_shelf.shelf import Shelf

    root, _, _ = source(tmp_path)
    mc = tmp_path / "mc"
    mc_export(mc)
    args = dict(cos_root=root, mc_root=mc, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    shelf = Shelf(args["shelf_root"])
    first = run(**args)
    assert first["state"] == "ok"
    log = shelf.ledger_dir / "ledger.jsonl"
    rows = fsio.read_jsonl(log)
    writes = []
    write = fsio.write_json

    def observe(path, doc):
        if path == shelf.index_path:
            writes.append(path)
        return write(path, doc)

    monkeypatch.setattr(fsio, "write_json", observe)
    again = run(**args)
    assert again["state"] == "ok" and not writes
    assert again["receipts"] == [dict(r, outcome="unchanged") for r in first["receipts"]]
    replay = fsio.read_jsonl(log)[len(rows):]
    assert len(rows) == len(replay) == 2
    assert replay == [dict(old, at=new["at"], outcome="unchanged") for old, new in zip(rows, replay)]
    shelf._dirty.write_bytes(b"1")
    assert run(**args)["state"] == "ok"
    assert len(writes) == 1 and not shelf._dirty.exists()


def test_replay_cannot_skip_low_disk_or_failed_ledger(tmp_path, monkeypatch):
    from core.memory_shelf import ledger

    root, _, _ = source(tmp_path)
    mc = tmp_path / "mc"
    mc_export(mc)
    args = dict(cos_root=root, mc_root=mc, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs")
    assert run(**args, min_free=0)["state"] == "ok"
    assert run(**args, min_free=2**62)["state"] == "failed"
    assert not args["index_path"].exists()
    assert run(**args, min_free=0)["state"] == "ok"

    def fail(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(ledger, "record", fail)
    report = run(**args, min_free=0)
    assert report["state"] == "failed" and not report["receipts"]
    assert not args["index_path"].exists()


@pytest.mark.parametrize("dirty", [False, True])
def test_misdirected_dev_catalogue_cannot_change_another_record(tmp_path, dirty):
    from core.memory_shelf import fsio
    from core.memory_shelf.shelf import Shelf

    root, _, _ = source(tmp_path)
    mc = tmp_path / "mc"
    mc_export(mc)
    args = dict(cos_root=root, mc_root=mc, shelf_root=tmp_path / "shelf",
                index_path=tmp_path / "index" / "memory.sqlite", jobs_root=tmp_path / "jobs", min_free=0)
    assert run(**args)["state"] == "ok"
    shelf = Shelf(args["shelf_root"])
    index = shelf.index()
    cos_key = next(k for k in index if k.startswith("minimoi-cos:"))
    mc_key = next(k for k in index if k.startswith("minimoi-mc:"))
    folder = shelf.main_path(index[mc_key]).parent
    before = {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()}
    index[cos_key] = dict(index[mc_key])
    fsio.write_json(shelf.index_path, index)
    if dirty:
        shelf._dirty.write_bytes(b"1")
    result = run(**args)
    assert result["errors"].get("receipt_mismatch") == 1
    assert {p: p.read_bytes() for p in folder.rglob("*") if p.is_file()} == before
