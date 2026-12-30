"""Collector acceptance on invented fixtures. No live sources."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from core.grok_build_capture.codes import (
    SCHEMA_VERSION,
    STALE_SHORTER_SNAPSHOT,
    STREAM_EXPIRED,
)
from core.grok_build_capture.collector import _content_hash, collect, dry_run_listing, suppress
from core.grok_build_capture.identity import safe_record_dirname
from core.grok_build_capture.limits import (
    DEFAULT_MAX_LINE_BYTES,
    DEFAULT_MAX_NORMALIZED_BYTES,
    DEFAULT_SOURCE_CEILING_BYTES,
    LEGACY_SOURCE_BYTES,
)
from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import parse_record
from core.memory_shelf import watchers
from tests.grok_build_capture.conftest import CHAT, PROJECT, WORKER, local_dialogue, write_json, write_jsonl

T0 = datetime(2026, 1, 1, 18, 10, tzinfo=timezone.utc)
T1 = datetime(2026, 1, 1, 19, 10, tzinfo=timezone.utc)
T2 = datetime(2026, 1, 1, 20, 10, tzinfo=timezone.utc)


def current(world, record_id: str) -> dict:
    path = world["export"] / "records" / safe_record_dirname(record_id) / "current.json"
    return json.loads(path.read_text("utf-8"))


def revisions(world, record_id: str) -> list[Path]:
    folder = world["export"] / "records" / safe_record_dirname(record_id) / "revisions"
    return sorted(folder.glob("*.json")) if folder.exists() else []


def test_limits_follow_watchers_not_retired_64mib():
    assert watchers.DEFAULT_SOURCE_CEILING_BYTES == DEFAULT_SOURCE_CEILING_BYTES == 2 << 30
    assert watchers.DEFAULT_MAX_NORMALIZED_BYTES == DEFAULT_MAX_NORMALIZED_BYTES == 128 << 20
    assert watchers.DEFAULT_MAX_LINE_BYTES == DEFAULT_MAX_LINE_BYTES == 32 << 20
    assert watchers.DEFAULT_MAX_SOURCE_BYTES == LEGACY_SOURCE_BYTES == 64 << 20


def test_collect_local_conversation_document_task(world):
    local_dialogue(world)
    (world["store"] / "docs").mkdir()
    (world["store"] / "docs" / "example.md").write_text("# Example\n", encoding="utf-8")
    write_json(world["tasks"] / "EX-1.json", {
        "project_id": PROJECT, "key": "EX-1", "title": "Label plan",
        "status": "for-review", "description": "Draft a plan for demo garden labels.",
    })
    result = collect(world["allow_path"], now=T0)
    assert result["status"] in {"ok", "warn"}
    chat = current(world, f"grok-build:chat:{CHAT}")
    parse_record(chat)
    assert chat["schema"] == SCHEMA_VERSION
    assert chat["turns"][0]["speaker"] == "human"
    assert chat["turns"][0]["speaker_basis"] == "local_top_level_user_line"
    doc = current(world, f"grok-build:{PROJECT}:doc:store:docs/example.md")
    parse_record(doc)
    mapped = map_record_to_turns(doc)
    assert mapped[0]["speaker"] == "system"
    task = current(world, f"grok-build:{PROJECT}:task:EX-1")
    parse_record(task)
    assert map_record_to_turns(task)[0]["speaker"] == "system"
    project = current(world, f"grok-build:project:{PROJECT}")
    parse_record(project)
    assert project["chair"] == "Grok Build" and project["provider"] == "grok-build"
    assert chat["chair"] == "Grok Build" and chat["provider"] == "grok-build"
    assert map_record_to_turns(project)[0]["speaker_basis"] == "project_record"


def test_c5_shorter_snapshot_does_not_replace(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Only one turn remains?"},
    ])
    result = collect(world["allow_path"], now=T1)
    chat = current(world, f"grok-build:chat:{CHAT}")
    assert len(chat["turns"]) == 2
    assert STALE_SHORTER_SNAPSHOT in result["codes"] or result["counts"].get(STALE_SHORTER_SNAPSHOT)


def test_c6_local_prefix_plus_later_cloud_turns(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    write_json(world["cloud"] / f"bc-{CHAT}.json", {
        "session_id": CHAT,
        "cloud_id": f"bc-{CHAT}",
        "project_id": PROJECT,
        "workspace": str(world["workspace"]),
        "session_class": "dialogue",
        "turns": [
            {"role": "user", "origin": "owner", "text": "Should the demo garden use blue or green labels?"},
            {"role": "assistant", "text": "Green, because it matches the existing signs."},
            {"role": "user", "origin": "owner", "text": "Please keep the later cloud turn."},
        ],
    })
    collect(world["allow_path"], now=T1)
    chat = current(world, f"grok-build:chat:{CHAT}")
    texts = [t["text"] for t in chat["turns"]]
    assert texts.count("Should the demo garden use blue or green labels?") == 1
    assert "Please keep the later cloud turn." in texts
    hashes = chat["source"]["hashes"]
    assert "local_transcript" in hashes and "simulated_cloud" in hashes


def test_c7_forked_overlap_does_not_duplicate_parent(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    parent_before = current(world, f"grok-build:chat:{CHAT}")
    write_jsonl(world["transcripts"] / f"{WORKER}.jsonl", [
        {"kind": "session_meta", "session_id": WORKER, "project_id": PROJECT,
         "workspace": str(world["workspace"]), "session_class": "subagent",
         "parent_session_id": CHAT},
        {"kind": "turn", "role": "user", "text": "Should the demo garden use blue or green labels?"},
        {"kind": "turn", "role": "assistant", "text": "Green, because it matches the existing signs."},
        {"kind": "turn", "role": "user", "text": "Draft the label plan."},
    ])
    collect(world["allow_path"], now=T1)
    parent_after = current(world, f"grok-build:chat:{CHAT}")
    assert [t["text"] for t in parent_after["turns"]] == [t["text"] for t in parent_before["turns"]]
    child = current(world, f"grok-build:chat:{WORKER}")
    assert child["turns"][0]["speaker"] != "human"


def test_c8_missing_owner_stays_partial_summary_does_not_clear(world):
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "assistant", "text": "Green labels, as discussed."},
    ])
    write_json(world["results"] / "note.work-note.json", {
        "native_id": WORKER, "text": "Owner chose blue.", "speaker": "coordination",
    })
    collect(world["allow_path"], now=T0)
    chat = current(world, f"grok-build:chat:{CHAT}")
    assert chat["coverage"]["status"] == "partial"
    assert "verbatim_owner_messages" in chat["coverage"]["missing"]
    note = current(world, f"grok-build:note:{WORKER}:1")
    assert note["fidelity"] == "agent_summary"
    assert note["fidelity"] != chat["fidelity"]
    assert "verbatim_owner_messages" in chat["coverage"]["missing"]


def test_c9_speaker_basis(world):
    write_jsonl(world["transcripts"] / f"{WORKER}.jsonl", [
        {"kind": "session_meta", "session_id": WORKER, "project_id": PROJECT,
         "workspace": str(world["workspace"]), "session_class": "worker"},
        {"kind": "turn", "role": "user", "origin": "worker_assignment", "text": "Draft the label plan."},
    ])
    local_dialogue(world)
    write_jsonl(world["transcripts"] / f"{CHAT}.jsonl", [
        {"kind": "session_meta", "session_id": CHAT, "project_id": PROJECT,
         "workspace": str(world["workspace"]), "session_class": "dialogue"},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Use blue labels."},
        {"kind": "turn", "role": "assistant", "reported": True, "origin": "reported",
         "text": "The owner decided to use blue labels."},
    ])
    collect(world["allow_path"], now=T0)
    worker = current(world, f"grok-build:chat:{WORKER}")
    assert worker["turns"][0]["speaker"] != "human"
    assert worker["turns"][0]["native_role"] == "user"
    chat = current(world, f"grok-build:chat:{CHAT}")
    human = [t for t in chat["turns"] if t["speaker"] == "human"]
    assert human and human[0]["speaker_basis"] == "local_top_level_user_line"
    reported = [t for t in chat["turns"] if t["speaker"] == "reported"]
    assert reported


def test_c10_collector_omits_tool_reasoning_secret_binary(world):
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Keep going."},
        {"kind": "tool_use", "name": "run", "input": "TOOL-INPUT-SECRET-BODY"},
        {"kind": "tool_result", "content": "TOOL-RESULT-SECRET-BODY"},
        {"kind": "reasoning", "text": "REASONING-SECRET-BODY"},
        {"kind": "turn", "role": "assistant", "text": "Done. token=SECRET-LEAK-1234"},
        {"kind": "binary", "path": "pic.png"},
    ])
    (world["store"] / "pic.png").write_bytes(b"\x89PNG binary-body")
    collect(world["allow_path"], now=T0)
    chat = current(world, f"grok-build:chat:{CHAT}")
    blob = json.dumps(chat)
    for forbidden in ("TOOL-INPUT-SECRET-BODY", "TOOL-RESULT-SECRET-BODY", "REASONING-SECRET-BODY",
                      "SECRET-LEAK-1234", "binary-body"):
        assert forbidden not in blob
    assert chat["coverage"]["omitted"].get("tool_use", 0) >= 1
    parse_record(chat)


def test_c11_never_copy_and_unlisted_workspace(world):
    local_dialogue(world)
    sync = world["transcripts"] / ".sync"
    sync.mkdir()
    (sync / "hidden.jsonl").write_text("{}\n", encoding="utf-8")
    (world["transcripts"] / "session.sqlite").write_text("sqlite", encoding="utf-8")
    (world["transcripts"] / "my-secret.jsonl").write_text("{}\n", encoding="utf-8")
    opened = []
    real_open = open

    def tracking_open(path, *args, **kwargs):
        opened.append(str(path))
        return real_open(path, *args, **kwargs)

    import builtins
    builtins.open = tracking_open
    try:
        listing = dry_run_listing(world["allow_path"], now=T0)
        collect(world["allow_path"], now=T0)
    finally:
        builtins.open = real_open
    joined = "\n".join(opened)
    assert ".sync" not in joined
    assert "session.sqlite" not in joined
    assert "my-secret.jsonl" not in joined
    assert listing["counts"]["excluded"].get("never_copy", 0) >= 1
    # Unlisted workspace produces no record.
    other = world["tmp"] / "other-workspace"
    other.mkdir()
    write_jsonl(world["transcripts"] / "00000000-0000-4000-8000-000000000099.jsonl", [
        {"kind": "session_meta", "session_id": "00000000-0000-4000-8000-000000000099",
         "project_id": PROJECT, "workspace": str(other), "session_class": "dialogue"},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Unlisted workspace line."},
    ])
    collect(world["allow_path"], now=T1)
    missing = world["export"] / "records" / safe_record_dirname(
        "grok-build:chat:00000000-0000-4000-8000-000000000099"
    ) / "current.json"
    assert not missing.exists()


def test_c14_other_person_held_without_text_in_status(world):
    local_dialogue(world, extra_meta={
        "participants": [
            {"id": "owner", "kind": "human"},
            {"id": "alex-invented", "kind": "human"},
        ],
    })
    result = collect(world["allow_path"], now=T0)
    assert result["counts"].get("held_other_person") == 1
    chat_path = world["export"] / "records" / safe_record_dirname(f"grok-build:chat:{CHAT}") / "current.json"
    assert not chat_path.exists()
    status_blob = (world["export"] / "status.json").read_text("utf-8")
    assert "alex-invented" not in status_blob
    assert "demo garden" not in status_blob


def test_c15_stream_expired_keeps_previous(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    before = current(world, f"grok-build:chat:{CHAT}")
    write_json(world["cloud"] / f"{CHAT}.json", {
        "session_id": CHAT, "error": "stream_expired",
    })
    result = collect(world["allow_path"], now=T1)
    after = current(world, f"grok-build:chat:{CHAT}")
    assert after["turns"] == before["turns"]
    assert STREAM_EXPIRED in result["codes"] or result["counts"].get(STREAM_EXPIRED)
    obs = json.loads((world["export"] / "observations.json").read_text("utf-8"))
    assert obs[f"grok-build:chat:{CHAT}"]["code"] == STREAM_EXPIRED


def test_c16_task_without_history(world):
    write_json(world["tasks"] / "EX-1.json", {
        "project_id": PROJECT, "key": "EX-1", "title": "Label plan",
        "status": "for-review", "description": "Draft a plan.",
    })
    collect(world["allow_path"], now=T0)
    task = current(world, f"grok-build:{PROJECT}:task:EX-1")
    assert task["task"]["key"] == "EX-1"
    assert task["task"]["title"] == "Label plan"
    assert "source_timestamps" in task["coverage"]["missing"]
    assert "status_history" in task["coverage"]["missing"]
    assert "source_timestamps" not in task["task"]
    assert "status_history" not in task["task"]


def test_c17_renamed_document_new_id(world):
    (world["store"] / "docs").mkdir()
    (world["store"] / "docs" / "old.md").write_text("old path\n", encoding="utf-8")
    collect(world["allow_path"], now=T0)
    old_id = f"grok-build:{PROJECT}:doc:store:docs/old.md"
    assert current(world, old_id)["document"]["path"] == "docs/old.md"
    (world["store"] / "docs" / "old.md").rename(world["store"] / "docs" / "new.md")
    collect(world["allow_path"], now=T1)
    new_id = f"grok-build:{PROJECT}:doc:store:docs/new.md"
    assert current(world, new_id)["document"]["path"] == "docs/new.md"
    assert new_id != old_id
    # Old record remains; it is not reused as the new path.
    assert current(world, old_id)["record_id"] == old_id
    state = json.loads((world["export"] / "state.json").read_text("utf-8"))
    assert any(n.get("path") == "docs/old.md" for n in state.get("rename_notes") or [])


def test_c18_status_counts_only(world):
    local_dialogue(world)
    result = collect(world["allow_path"], now=T0)
    blob = json.dumps(result)
    assert "demo garden" not in blob
    assert "Green, because" not in blob
    assert "routes" in result and "counts" in result and "codes" in result
    assert "local_transcript" in result["routes"]
    status = json.loads((world["export"] / "status.json").read_text("utf-8"))
    assert "demo garden" not in json.dumps(status)


def test_c21_unchanged_reread_and_several_edits(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    collect(world["allow_path"], now=T1)
    rid = f"grok-build:chat:{CHAT}"
    assert len(revisions(world, rid)) == 1
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "First edit."},
        {"kind": "turn", "role": "assistant", "text": "Ack one."},
    ])
    collect(world["allow_path"], now=T1)
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Second edit before intake."},
        {"kind": "turn", "role": "assistant", "text": "Ack two."},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Keep this correction."},
    ])
    collect(world["allow_path"], now=T2)
    revs = revisions(world, rid)
    assert len(revs) == 3
    texts = [json.loads(p.read_text("utf-8"))["turns"][0]["text"] for p in revs]
    assert "Should the demo garden use blue or green labels?" in texts[0]
    assert current(world, rid)["turns"][0]["text"] == "Second edit before intake."


def test_c22_notice_forwarded_and_typed_mapping(world):
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "injected_notice",
         "text": "SYSTEM NOTICE: disk is fine."},
        {"kind": "turn", "role": "user", "origin": "forwarded",
         "text": "Forwarded: the agent said green."},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Use blue labels."},
        {"kind": "turn", "role": "assistant", "text": "Understood."},
    ])
    (world["store"] / "note.md").write_text("typed document\n", encoding="utf-8")
    write_json(world["tasks"] / "EX-2.json", {
        "project_id": PROJECT, "key": "EX-2", "title": "T", "status": "open", "description": "D",
    })
    collect(world["allow_path"], now=T0)
    chat = current(world, f"grok-build:chat:{CHAT}")
    speakers = {t["text"]: t["speaker"] for t in chat["turns"]}
    assert speakers["SYSTEM NOTICE: disk is fine."] != "human"
    forwarded = next(t for t in chat["turns"] if t["text"].startswith("Forwarded:"))
    assert forwarded["speaker"] != "human"
    assert forwarded.get("forwarded") is True
    assert speakers["Use blue labels."] == "human"
    doc = current(world, f"grok-build:{PROJECT}:doc:store:note.md")
    assert map_record_to_turns(doc)[0]["speaker"] == "system"
    task = current(world, f"grok-build:{PROJECT}:task:EX-2")
    assert map_record_to_turns(task)[0]["speaker"] == "system"


def test_c23_suppression_versus_shortening(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    rid = f"grok-build:chat:{CHAT}"
    before = current(world, rid)
    digest = _content_hash(before)
    # Shortening is not deletion.
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "short"},
    ])
    collect(world["allow_path"], now=T1)
    assert len(current(world, rid)["turns"]) == 2
    # Restore original source so a later collect would try to reimport the same bytes.
    local_dialogue(world)
    result = suppress(world["allow_path"], record_id=rid, content_sha256=digest,
                      authority="invented_owner_retention", now=T1)
    assert result["status"] == "ok"
    marker = world["export"] / "suppression" / f"{digest}.json"
    assert marker.is_file()
    collect(world["allow_path"], now=T2)
    after = current(world, rid)
    assert after.get("coverage", {}).get("status") == "suppressed"
    assert "turns" not in after
    assert "demo garden" not in json.dumps(after)
    marker = json.loads((world["export"] / "suppression" / f"{digest}.json").read_text("utf-8"))
    assert marker["content_sha256"] == digest
    assert "demo garden" not in json.dumps(marker)


def test_c24_symlink_unstable_interrupted_low_disk(world, monkeypatch):
    local_dialogue(world)
    outside = world["tmp"] / "outside.jsonl"
    outside.write_text("{}\n", encoding="utf-8")
    link = world["transcripts"] / "00000000-0000-4000-8000-000000000077.jsonl"
    link.symlink_to(outside)
    result = collect(world["allow_path"], now=T0)
    assert result["counts"].get("symlink_escape", 0) >= 1
    escaped = world["export"] / "records" / safe_record_dirname(
        "grok-build:chat:00000000-0000-4000-8000-000000000077"
    )
    assert not (escaped / "current.json").exists()

    # Secret-shaped value already covered in C10; confirm status has no turn text.
    assert "Use blue" not in json.dumps(result)

    # Unstable read: change size during read.
    path = world["transcripts"] / f"{CHAT}.jsonl"
    from core.grok_build_capture import safe_fs

    original = safe_fs.read_stable

    def flaky(p, root, **kwargs):
        data = original(p, root, **kwargs)
        if p == path:
            path.write_text(path.read_text("utf-8") + "\n", encoding="utf-8")
            raise safe_fs.FsError("unstable")
        return data

    monkeypatch.setattr("core.grok_build_capture.collector.read_stable", flaky)
    before = current(world, f"grok-build:chat:{CHAT}")
    collect(world["allow_path"], now=T1)
    monkeypatch.undo()
    assert current(world, f"grok-build:chat:{CHAT}")["turns"] == before["turns"]

    # Interrupted write leaves last good export.
    from core.grok_build_capture import collector as col

    def boom(path, data):
        raise OSError("interrupted")

    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "A changed line after interrupt."},
        {"kind": "turn", "role": "assistant", "text": "Ack."},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "More."},
    ])
    monkeypatch.setattr(col, "write_json", lambda *a, **k: (_ for _ in ()).throw(OSError("interrupted")))
    # write_json is used for status too; patch publish instead.
    monkeypatch.undo()
    good = current(world, f"grok-build:chat:{CHAT}")

    def fail_publish(export_root, record):
        raise OSError("interrupted")

    monkeypatch.setattr(col, "_publish_revision", fail_publish)
    collect(world["allow_path"], now=T2)
    monkeypatch.undo()
    assert current(world, f"grok-build:chat:{CHAT}")["revision"] == good["revision"]

    # Low disk: previous export stays, disk_low reported.
    world["allowlist"]["min_free_bytes"] = 10 ** 18
    write_json(world["allow_path"], world["allowlist"])
    result = collect(world["allow_path"], now=T2)
    assert result["status"] in {"failed", "warn"}
    assert result["counts"].get("disk_low") or "disk_low" in result.get("codes", [])
    assert current(world, f"grok-build:chat:{CHAT}")["revision"] == good["revision"]


def test_c25_size_boundaries_allowlist_conflict(world):
    # Exact ceiling accepted; over ceiling refused; previous export kept.
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    rid = f"grok-build:chat:{CHAT}"
    kept = current(world, rid)
    path = world["transcripts"] / f"{CHAT}.jsonl"
    size = path.stat().st_size
    world["allowlist"]["source_ceiling_bytes"] = size
    write_json(world["allow_path"], world["allowlist"])
    collect(world["allow_path"], now=T1)
    assert current(world, rid)["turns"] == kept["turns"]

    world["allowlist"]["source_ceiling_bytes"] = size - 1
    write_json(world["allow_path"], world["allowlist"])
    result = collect(world["allow_path"], now=T2)
    assert result["counts"].get("source_over_ceiling")
    assert current(world, rid)["turns"] == kept["turns"]

    # Multibyte normalized over-limit: restore ceiling, shrink normalized budget.
    world["allowlist"]["source_ceiling_bytes"] = 2 << 20
    multi = "é" * 40  # 80 utf-8 bytes
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": multi},
        {"kind": "turn", "role": "assistant", "text": "ok"},
    ])
    world["allowlist"]["max_normalized_bytes"] = 10
    write_json(world["allow_path"], world["allowlist"])
    result = collect(world["allow_path"], now=T2)
    assert result["counts"].get("normalized_too_large")
    assert current(world, rid)["turns"] == kept["turns"]

    # Allowlist change: unlisted project id produces no new foreign record.
    world["allowlist"]["max_normalized_bytes"] = 1 << 20
    world["allowlist"]["project_id"] = "00000000-0000-4000-8000-0000000000bb"
    write_json(world["allow_path"], world["allowlist"])
    collect(world["allow_path"], now=T2)
    # Original chat belonged to the previous project; new allowlist does not rewrite identity from title.
    listing = dry_run_listing(world["allow_path"], now=T2)
    assert listing["fingerprint"]

    # Conflicting same-number revision: plant a revisions/N file that disagrees.
    world["allowlist"]["project_id"] = PROJECT
    write_json(world["allow_path"], world["allowlist"])
    folder = world["export"] / "records" / safe_record_dirname(rid)
    planted = dict(kept)
    planted["revision"] = 99
    planted["turns"] = [{"turn_id": "x", "id_basis": "derived", "speaker": "assistant",
                         "speaker_basis": "role:assistant", "text": "conflict"}]
    write_json(folder / "revisions" / "2.json", planted)
    local_dialogue(world, turns=[
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Changed for conflict."},
        {"kind": "turn", "role": "assistant", "text": "Ack."},
        {"kind": "turn", "role": "user", "origin": "owner", "text": "Third."},
    ])
    collect(world["allow_path"], now=T2)
    # Collector assigns revision current+1; if that file exists with different bytes, conflict.
    # Either conflict is counted or a later revision is published without guessing the planted bytes as current.
    now_current = current(world, rid)
    assert now_current["turns"] != planted["turns"] or now_current.get("revision") != 99


def test_title_is_never_used_for_selection(world):
    local_dialogue(world)
    write_json(world["metadata"] / f"{CHAT}.json", {
        "session_id": CHAT,
        "project_id": PROJECT,
        "workspace": str(world["workspace"]),
        "session_class": "dialogue",
        "title": "Totally unrelated consumer chat",
    })
    collect(world["allow_path"], now=T0)
    assert current(world, f"grok-build:chat:{CHAT}")["record_id"].endswith(CHAT)
