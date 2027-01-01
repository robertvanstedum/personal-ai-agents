"""Invented temporary roots only. No live Grok paths."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

PROJECT = "00000000-0000-4000-8000-0000000000aa"
CHAT = "00000000-0000-4000-8000-000000000001"
WORKER = "00000000-0000-4000-8000-000000000002"
OWNER = "owner"


def write_json(path: Path, doc) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


@pytest.fixture
def world(tmp_path: Path):
    workspace = tmp_path / "workspace"
    transcripts = tmp_path / "transcripts"
    metadata = tmp_path / "session-meta"
    store = tmp_path / "store-files"
    results = tmp_path / "results"
    tasks = tmp_path / "tasks"
    cloud = tmp_path / "simulated-cloud"
    export = tmp_path / "export"
    for folder in (workspace, transcripts, metadata, store, results, tasks, cloud, export):
        folder.mkdir()
    allowlist = {
        "schema": "minimoi.grok-build-allowlist/1",
        "policy_version": "grok-build-select-v1",
        "project_id": PROJECT,
        "workspace": str(workspace),
        "transcript_root": str(transcripts),
        "session_metadata_root": str(metadata),
        "store_files_root": str(store),
        "results_root": str(results),
        "task_snapshot_root": str(tasks),
        "simulated_cloud_root": str(cloud),
        "export_root": str(export),
        "trusted_owner_ids": [OWNER],
        "routes": [
            "local_transcript", "session_metadata", "store_mirror", "results",
            "task_snapshot", "simulated_cloud",
        ],
        "min_free_bytes": 0,
        "source_ceiling_bytes": 2 << 20,
        "max_normalized_bytes": 1 << 20,
        "max_line_bytes": 64 << 10,
    }
    allow_path = tmp_path / "allowlist.json"
    write_json(allow_path, allowlist)
    return {
        "tmp": tmp_path,
        "workspace": workspace,
        "transcripts": transcripts,
        "metadata": metadata,
        "store": store,
        "results": results,
        "tasks": tasks,
        "cloud": cloud,
        "export": export,
        "allowlist": allowlist,
        "allow_path": allow_path,
    }


def local_dialogue(world, *, turns=None, session=CHAT, extra_meta=None, filename=None):
    rows = [{
        "kind": "session_meta",
        "session_id": session,
        "project_id": PROJECT,
        "workspace": str(world["workspace"]),
        "session_class": "dialogue",
        **(extra_meta or {}),
    }]
    if turns is None:
        turns = [
            {"kind": "turn", "id": "t0u", "role": "user", "origin": "owner",
             "text": "Should the demo garden use blue or green labels?", "at": "2026-01-01T18:00:00Z"},
            {"kind": "turn", "role": "assistant",
             "text": "Green, because it matches the existing signs.", "at": "2026-01-01T18:01:00Z"},
        ]
    rows.extend(turns)
    write_jsonl(world["transcripts"] / f"{filename or session}.jsonl", rows)
    write_json(world["metadata"] / f"{session}.json", {
        "session_id": session,
        "project_id": PROJECT,
        "workspace": str(world["workspace"]),
        "session_class": "dialogue",
        "title": "Invented title that must not select",
        **(extra_meta or {}),
    })
    return world["transcripts"] / f"{filename or session}.jsonl"
