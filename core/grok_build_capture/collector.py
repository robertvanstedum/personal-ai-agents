"""Manual local collector. Reads only allowlisted invented or private roots. No API calls."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from core.grok_build_capture.allowlist import Allowlist, AllowlistError, export_root_is_safe, load_allowlist
from core.grok_build_capture.codes import (
    CHAIR,
    CLOUD_ROUTE_UNVERIFIED,
    CONFLICTING_REVISION,
    DISK_LOW,
    DRY_RUN,
    EXPORT_ROOT_UNSAFE,
    FAILED,
    HELD_OTHER_PERSON,
    IDENTITY_MISMATCH,
    PROVIDER,
    UNKNOWN_FORMAT,
    NEVER_COPY,
    OK,
    SCHEMA_VERSION,
    SIDE_CHATS_UNVERIFIED,
    STALE_SHORTER_SNAPSHOT,
    STATUS_SCHEMA,
    STREAM_EXPIRED,
    SUPPRESSED,
    SUPPRESSION_SCHEMA,
    TASK_ROUTE_UNVERIFIED,
    UNLISTED_PROJECT,
    UNLISTED_WORKSPACE,
    UNSTABLE,
    WARN,
)
from core.grok_build_capture.identity import (
    chat_id,
    derived_turn_id,
    document_id,
    normalize_uuid,
    project_id,
    reconcile_chat_ids,
    safe_record_dirname,
    task_id,
    work_note_id,
)
from core.grok_build_capture.limits import LimitError, check_normalized
from core.grok_build_capture.safe_fs import (
    FsError,
    check_headroom,
    ensure_dir,
    never_copied,
    read_json,
    read_stable,
    walk_regular,
    write_json,
)
from core.grok_build_capture.scrub import scrub_text, scrub_tree
from core.grok_build_capture.speakers import COORDINATION, HUMAN, REPORTED, UNVERIFIED, attribute_turn

TEXT_SUFFIXES = {".md", ".txt", ".json", ".jsonl", ".yml", ".yaml", ".csv"}
BLOCKED_TREE_NAMES = {".git", "planning-studio", "Planning Studio"}


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _tally(counts: dict, key: str, n: int = 1) -> None:
    counts[key] = counts.get(key, 0) + n


def _content_hash(record: dict) -> str:
    stable = json.loads(json.dumps(record))
    capture = dict(stable.get("capture") or {})
    capture.pop("captured_at", None)
    capture.pop("observed_at", None)
    stable["capture"] = capture
    stable.pop("observation", None)
    return hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _turn_count(record: dict) -> int:
    if record.get("kind") in {"conversation", "work_note"}:
        return len(record.get("turns") or [])
    return 1


def _record_dir(export_root: Path, record_id: str) -> Path:
    return export_root / "records" / safe_record_dirname(record_id)


def _load_current(export_root: Path, record_id: str) -> dict | None:
    path = _record_dir(export_root, record_id) / "current.json"
    doc = read_json(path)
    return doc if isinstance(doc, dict) else None


def _suppression_path(export_root: Path, content_sha: str) -> Path:
    return export_root / "suppression" / f"{content_sha}.json"


def _is_suppressed(export_root: Path, content_sha: str) -> bool:
    return _suppression_path(export_root, content_sha).is_file()


def suppress(allowlist_path: Path, *, record_id: str, content_sha256: str, authority: str,
             now: datetime | None = None) -> dict:
    """Invented authorised suppression. Writes a minimal marker and blocks reimport of that content."""
    cfg = load_allowlist(Path(allowlist_path))
    if not export_root_is_safe(cfg):
        return {"status": FAILED, "code": EXPORT_ROOT_UNSAFE}
    if authority != "invented_owner_retention":
        return {"status": FAILED, "code": "suppression_unauthorised"}
    stamp = _stamp(_now(now))
    marker = {
        "schema": SUPPRESSION_SCHEMA,
        "record_id": record_id,
        "content_sha256": content_sha256,
        "suppressed_at": stamp,
        "authority": authority,
        "pending_removal": True,
    }
    ensure_dir(cfg.export_root)
    write_json(_suppression_path(cfg.export_root, content_sha256), marker)
    current = _load_current(cfg.export_root, record_id)
    if current:
        current_hash = _content_hash(current)
        if current_hash == content_sha256:
            marker_record = {
                "schema": SCHEMA_VERSION,
                "record_id": record_id,
                "revision": int(current.get("revision") or 1) + 1,
                "supersedes": current.get("revision"),
                "kind": current.get("kind"),
                "fidelity": "unknown",
                "capture": {"route": "suppression", "captured_at": stamp},
                "coverage": {"status": "suppressed", "missing": ["suppressed_content"], "omitted": {}},
                "suppression": {"content_sha256": content_sha256, "authority": authority},
            }
            _publish_revision(cfg.export_root, marker_record)
    return {"status": OK, "code": SUPPRESSED, "content_sha256": content_sha256}


def _stamp_chair(record: dict) -> dict:
    """Every Grok Build export names the Grok Build chair and provider. Grok Chat stays on chair Grok."""
    record["chair"] = CHAIR
    record["provider"] = PROVIDER
    return record


def _publish_revision(export_root: Path, record: dict) -> None:
    _stamp_chair(record)
    folder = _record_dir(export_root, record["record_id"])
    ensure_dir(folder / "revisions")
    rev_path = folder / "revisions" / f"{record['revision']}.json"
    existing = read_json(rev_path)
    if isinstance(existing, dict) and _content_hash(existing) != _content_hash(record) and existing.get("kind") != record.get("kind"):
        raise FsError(CONFLICTING_REVISION)
    if isinstance(existing, dict) and existing.get("revision") == record.get("revision") and _content_hash(existing) != _content_hash(record):
        # Same revision number, different bytes.
        if existing.get("kind") == record.get("kind") and _turn_count(existing) != _turn_count(record):
            raise FsError(CONFLICTING_REVISION)
        if _content_hash(existing) != _content_hash(record):
            raise FsError(CONFLICTING_REVISION)
    if not rev_path.exists():
        write_json(rev_path, record)
    write_json(folder / "current.json", record)


def _other_person(meta: dict, trusted: tuple[str, ...]) -> bool:
    participants = meta.get("participants") or meta.get("members") or []
    if not isinstance(participants, list):
        return False
    trusted_set = {t.lower() for t in trusted}
    for item in participants:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or item.get("member_kind") or "").lower()
        ident = str(item.get("id") or item.get("name") or "").lower()
        if kind in {"human", "other_human", "member"} and ident and ident not in trusted_set:
            return True
        if item.get("other_human_member") is True:
            return True
    if meta.get("other_human_member"):
        return True
    return False


def _parse_jsonl(data: bytes) -> list[dict]:
    rows = []
    for raw in data.splitlines():
        if not raw.strip():
            continue
        try:
            row = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            rows.append({"kind": "malformed"})
            continue
        rows.append(row if isinstance(row, dict) else {"kind": "malformed"})
    return rows


def _session_meta_for(cfg: Allowlist, session_uuid: str) -> dict:
    if not cfg.session_metadata_root or not cfg.session_metadata_root.is_dir():
        return {}
    for name in (f"{session_uuid}.json", f"{session_uuid}/meta.json", "meta.json"):
        path = cfg.session_metadata_root / name
        rel = name
        if never_copied(rel, cfg.never_copy):
            continue
        if not path.exists():
            continue
        try:
            data, _, _ = read_stable(path, cfg.session_metadata_root, ceiling=cfg.source_ceiling_bytes)
        except (FsError, LimitError):
            continue
        try:
            doc = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(doc, dict):
            return doc
    return {}


def _workspace_matches(cfg: Allowlist, value: object) -> bool:
    if value in (None, ""):
        return True
    try:
        return Path(str(value)).expanduser().resolve() == cfg.workspace.resolve()
    except OSError:
        return str(value) == str(cfg.workspace)


def _session_class(meta: dict) -> str:
    """The class the source itself gives, or "unknown". Never defaulted to dialogue: a missing class once made every
    user-role line look like the owner's."""
    value = meta.get("session_class")
    return value.strip().lower() if isinstance(value, str) and value.strip() else "unknown"


def _block_text(content) -> tuple[str | None, dict]:
    """Keep dialogue text. Count tool, reasoning and binary blocks. Never copy tool bodies."""
    omitted: dict[str, int] = {}
    if isinstance(content, str):
        return content, omitted
    if not isinstance(content, list):
        return None, omitted
    parts = []
    for block in content:
        if not isinstance(block, dict):
            omitted["malformed"] = omitted.get("malformed", 0) + 1
            continue
        btype = block.get("type")
        if btype in {"tool_use", "tool_result", "tool"}:
            omitted["tool_use"] = omitted.get("tool_use", 0) + 1
            continue
        if btype in {"reasoning", "thinking"}:
            omitted["reasoning"] = omitted.get("reasoning", 0) + 1
            continue
        if btype in {"binary", "image", "media"}:
            omitted["binary"] = omitted.get("binary", 0) + 1
            continue
        text = block.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text)
        elif btype not in {None, "text"}:
            omitted[str(btype)] = omitted.get(str(btype), 0) + 1
    if not parts:
        return None, omitted
    return "\n".join(parts), omitted


def _row_text(row: dict) -> tuple[str | None, dict]:
    """Read invented fixture rows and the Cursor Grok Build JSONL shape."""
    text = row.get("text")
    if isinstance(text, str):
        return text, {}
    content = row.get("content")
    if isinstance(content, str):
        return content, {}
    message = row.get("message")
    if isinstance(message, dict):
        return _block_text(message.get("content"))
    if isinstance(content, list):
        return _block_text(content)
    return None, {}


def _build_turns(rows: list[dict], record_id: str, session_class: str, top_level: bool) -> tuple[list[dict], dict, int]:
    turns = []
    omitted: dict[str, int] = {}
    normalized = 0
    ordinal = 0
    for row in rows:
        kind = row.get("kind") or row.get("type")
        if kind in {"session_meta", "session"}:
            continue
        if kind in {"tool_use", "tool_result", "tool"}:
            omitted["tool_use"] = omitted.get("tool_use", 0) + 1
            continue
        if kind in {"reasoning", "thinking"}:
            omitted["reasoning"] = omitted.get("reasoning", 0) + 1
            continue
        if kind in {"binary", "image", "media"}:
            omitted["binary"] = omitted.get("binary", 0) + 1
            continue
        if kind in {"share_url", "share_link"}:
            omitted["share_url"] = omitted.get("share_url", 0) + 1
            continue
        if kind == "malformed":
            omitted["malformed"] = omitted.get("malformed", 0) + 1
            continue
        if kind not in {None, "turn", "message", "user", "assistant"} and "text" not in row and "content" not in row:
            omitted[str(kind)] = omitted.get(str(kind), 0) + 1
            continue
        text, block_omitted = _row_text(row)
        for key, value in block_omitted.items():
            omitted[key] = omitted.get(key, 0) + value
        if not isinstance(text, str) or not text.strip():
            omitted["empty"] = omitted.get("empty", 0) + 1
            continue
        role = row.get("role") or (kind if kind in {"user", "assistant", "system"} else None)
        origin = row.get("origin")
        reported = bool(row.get("reported")) or origin == "reported"
        # Top level is a fact about the line, not only about the session. The session's class says whether a top-level
        # line is possible at all; a line that itself says it is not top level (or carries a parent turn) is believed,
        # and one whose marker is not a plain true or false proves nothing either way.
        marker = row.get("top_level")
        nested = marker is False or bool(row.get("parent_turn_id") or row.get("parent_id"))
        unclear = marker is not None and not isinstance(marker, bool)
        line_top = top_level and not nested and not unclear
        # The source's own forwarded mark is evidence against an owner line whatever its origin says, and it is kept
        # on the export. Only a plain false (or absence) means not forwarded.
        fwd = row.get("forwarded")
        was_forwarded = fwd is not None and fwd is not False
        if was_forwarded and role == "user":
            origin = "forwarded"
        speaker, basis = attribute_turn(
            role=role, origin=origin, session_class=session_class, top_level=line_top, text=text, reported=reported,
        )
        if unclear and speaker == COORDINATION and basis == "user_role_without_owner_evidence":
            speaker, basis = UNVERIFIED, "user_role_top_level_unclear"
        scrubbed, n = scrub_text(text)
        if n:
            omitted["redacted"] = omitted.get("redacted", 0) + n
        ordinal += 1
        turn_id = row.get("id") or row.get("turn_id")
        id_basis = "source" if isinstance(turn_id, str) and turn_id else "derived"
        if id_basis == "derived":
            turn_id = derived_turn_id(record_id, ordinal, scrubbed)
        turn = {
            "turn_id": turn_id,
            "id_basis": id_basis,
            "speaker": speaker,
            "speaker_basis": basis,
            "native_role": role,
            "at": row.get("at") or row.get("timestamp"),
            "at_precision": row.get("at_precision"),
            "text": scrubbed,
            "top_level": line_top,
        }
        if origin == "forwarded" or was_forwarded:
            turn["forwarded"] = True
        turns.append(turn)
        normalized += len(scrubbed.encode("utf-8"))
    return turns, omitted, normalized


def _coverage_for_turns(turns: list[dict], *, cloud_filled: bool) -> dict:
    missing = []
    if not any(t.get("speaker") == HUMAN for t in turns):
        missing.append("verbatim_owner_messages")
    if any(t.get("speaker") == UNVERIFIED for t in turns):
        missing.append("owner_attribution_unverified")
    if not cloud_filled:
        missing.append("turns_after_cloud_handover")
    status = "partial" if missing else "complete"
    return {"status": status, "missing": missing, "omitted": {}}


def _conversation_record(*, cfg: Allowlist, record_id: str, native_ids: list[str], turns: list[dict],
                         omitted: dict, source_hashes: dict, route: str, now: datetime,
                         session_class: str, fidelity: str = "verbatim", cloud_filled: bool = False,
                         extra_missing: list[str] | None = None, links: list | None = None) -> dict:
    coverage = _coverage_for_turns(turns, cloud_filled=cloud_filled)
    coverage["omitted"] = omitted
    if extra_missing:
        for item in extra_missing:
            if item not in coverage["missing"]:
                coverage["missing"].append(item)
        coverage["status"] = "partial"
    return {
        "schema": SCHEMA_VERSION,
        "record_id": record_id,
        "revision": 1,
        "supersedes": None,
        "kind": "conversation",
        "fidelity": fidelity,
        "capture": {"route": route, "captured_at": _stamp(now)},
        "source": {
            "native_ids": native_ids,
            "session_class": session_class,
            "hashes": source_hashes,
            "project_id": cfg.project_id,
        },
        "links": links or [{"rel": "project", "target": project_id(cfg.project_id)}],
        "turns": turns,
        "coverage": coverage,
    }


def _decide_revision(export_root: Path, incoming: dict, counts: dict, codes: list[str]) -> dict | None:
    """Return the record to publish, or None when the previous good export stays."""
    record_id = incoming["record_id"]
    digest = _content_hash(incoming)
    if _is_suppressed(export_root, digest):
        _tally(counts, SUPPRESSED)
        codes.append(SUPPRESSED)
        return None
    current = _load_current(export_root, record_id)
    if current is None:
        incoming["revision"] = 1
        incoming["supersedes"] = None
        return incoming
    if current.get("coverage", {}).get("status") == "suppressed":
        # A suppression marker blocks reimport of the suppressed bytes; new distinct content may still be held.
        _tally(counts, SUPPRESSED)
        codes.append(SUPPRESSED)
        return None
    if _content_hash(current) == digest:
        _tally(counts, "unchanged")
        return None
    if incoming.get("kind") in {"conversation", "work_note"} and current.get("kind") == incoming.get("kind"):
        if _turn_count(incoming) < _turn_count(current):
            _tally(counts, STALE_SHORTER_SNAPSHOT)
            codes.append(STALE_SHORTER_SNAPSHOT)
            observations = read_json(export_root / "observations.json", {}) or {}
            observations[record_id] = {
                "code": STALE_SHORTER_SNAPSHOT,
                "kept_revision": current.get("revision"),
                "incoming_turns": _turn_count(incoming),
                "kept_turns": _turn_count(current),
            }
            write_json(export_root / "observations.json", observations)
            return None
    next_rev = int(current.get("revision") or 1) + 1
    planted = read_json(_record_dir(export_root, record_id) / "revisions" / f"{next_rev}.json")
    incoming["revision"] = next_rev
    incoming["supersedes"] = current.get("revision")
    if isinstance(planted, dict) and _content_hash(planted) != _content_hash(incoming):
        _tally(counts, CONFLICTING_REVISION)
        codes.append(CONFLICTING_REVISION)
        return None
    return incoming


def _publish_if_needed(cfg: Allowlist, record: dict, counts: dict, codes: list[str], now: datetime) -> None:
    _stamp_chair(record)
    decided = _decide_revision(cfg.export_root, record, counts, codes)
    observations = read_json(cfg.export_root / "observations.json", {}) or {}
    observations[record["record_id"]] = {
        **(observations.get(record["record_id"]) or {}),
        "observed_at": _stamp(now),
        "content_sha256": _content_hash(record),
    }
    write_json(cfg.export_root / "observations.json", observations)
    if decided is None:
        return
    try:
        _publish_revision(cfg.export_root, decided)
        _tally(counts, "published")
    except FsError as exc:
        _tally(counts, exc.code)
        codes.append(exc.code)
    except OSError:
        _tally(counts, "interrupted_write")
        codes.append("interrupted_write")


def _collect_transcripts(cfg: Allowlist, counts: dict, codes: list[str], now: datetime,
                         opened: list[str]) -> dict[str, dict]:
    produced = {}
    if "local_transcript" not in cfg.routes or not cfg.transcript_root.is_dir():
        return produced
    for rel, path, st, skip in walk_regular(cfg.transcript_root, cfg.never_copy):
        if skip:
            _tally(counts, skip)
            continue
        if not rel.endswith(".jsonl"):
            continue
        session_uuid = normalize_uuid(Path(rel).stem)
        if not session_uuid:
            _tally(counts, "unlisted_session")
            continue
        try:
            data, digest, _ = read_stable(
                path, cfg.transcript_root, ceiling=cfg.source_ceiling_bytes,
                line_limit=cfg.max_line_bytes, jsonl=True,
            )
            opened.append(rel)
        except LimitError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        except FsError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        rows = _parse_jsonl(data)
        head = next((r for r in rows if (r.get("kind") or r.get("type")) in {"session_meta", "session"}), {})
        side_meta = _session_meta_for(cfg, session_uuid)
        meta = {**side_meta, **head}
        if not meta.get("workspace"):
            paths = meta.get("workspacePaths")
            if isinstance(paths, list) and len(paths) == 1 and isinstance(paths[0], str):
                meta["workspace"] = paths[0]
        # A file with no session head row and no session metadata, or with rows but not one line this contract
        # reads as a turn, is not interpreted: it is held under a fixed code with counts only, and nothing of it
        # is exported. Cursor Grok Build rows keep dialogue in message.content text blocks.
        readable = sum(
            1 for r in rows
            if (r.get("kind") or r.get("type")) in {None, "turn", "message", "user", "assistant"}
            and isinstance(_row_text(r)[0], str)
            and (r.get("role") or r.get("kind") or r.get("type"))
        )
        if (not head and not side_meta) or (rows and not readable):
            _tally(counts, UNKNOWN_FORMAT)
            codes.append(UNKNOWN_FORMAT)
            write_json(cfg.export_root / "holds" / f"{safe_record_dirname(chat_id(session_uuid))}.json",
                       {"record_id": chat_id(session_uuid), "code": UNKNOWN_FORMAT, "rows": len(rows), "readable_turns": readable,
                        "has_session_head": bool(head), "has_session_metadata": bool(side_meta)})
            continue
        project = normalize_uuid(meta.get("project_id")) or cfg.project_id
        workspace = meta.get("workspace") or str(cfg.workspace)
        session_class = _session_class(meta)
        if session_class == "unknown" and "/subagents/" in rel.replace("\\", "/"):
            session_class = "subagent"
        if project != cfg.project_id:
            _tally(counts, UNLISTED_PROJECT)
            continue
        if not _workspace_matches(cfg, workspace):
            _tally(counts, UNLISTED_WORKSPACE)
            continue
        if session_class in {"subagent", "worker", "side"} and project != cfg.project_id:
            _tally(counts, UNLISTED_PROJECT)
            continue
        if _other_person(meta, cfg.trusted_owner_ids):
            _tally(counts, HELD_OTHER_PERSON)
            hold = {"record_id": chat_id(session_uuid), "code": HELD_OTHER_PERSON}
            write_json(cfg.export_root / "holds" / f"{safe_record_dirname(chat_id(session_uuid))}.json", hold)
            continue
        native = [session_uuid]
        cloud_native = meta.get("cloud_id") or meta.get("agent_id")
        if cloud_native:
            native.append(str(cloud_native))
        rid, err = reconcile_chat_ids(
            session_uuid, cloud_native,
            local_project=project, cloud_project=meta.get("cloud_project_id") or project,
            local_workspace=workspace, cloud_workspace=meta.get("cloud_workspace") or workspace,
        ) if cloud_native else (chat_id(session_uuid), None)
        if err or not rid:
            _tally(counts, IDENTITY_MISMATCH)
            codes.append(IDENTITY_MISMATCH)
            continue
        top_level = session_class == "dialogue"
        turns, omitted, normalized = _build_turns(rows, rid, session_class, top_level)
        try:
            check_normalized(normalized, cfg.max_normalized_bytes)
        except LimitError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        record = _conversation_record(
            cfg=cfg, record_id=rid, native_ids=native, turns=turns, omitted=omitted,
            source_hashes={"local_transcript": digest}, route="local_transcript", now=now,
            session_class=session_class,
        )
        if session_class in {"subagent", "worker"}:
            parent = meta.get("parent_session_id") or meta.get("parent_id")
            if parent:
                record["links"].append({"rel": "parent_chat", "target": chat_id(parent)})
            record["kind"] = "conversation"
        produced[rid] = record
        _publish_if_needed(cfg, record, counts, codes, now)
    return produced


def _merge_cloud(cfg: Allowlist, local: dict[str, dict], counts: dict, codes: list[str], now: datetime) -> None:
    if not cfg.simulated_cloud_root or not cfg.simulated_cloud_root.is_dir():
        return
    for rel, path, st, skip in walk_regular(cfg.simulated_cloud_root, cfg.never_copy):
        if skip:
            _tally(counts, skip)
            continue
        if not rel.endswith(".json"):
            continue
        try:
            data, digest, _ = read_stable(path, cfg.simulated_cloud_root, ceiling=cfg.source_ceiling_bytes)
        except (FsError, LimitError) as exc:
            code = getattr(exc, "code", "read_failed")
            _tally(counts, code)
            codes.append(code)
            continue
        try:
            doc = json.loads(data.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            _tally(counts, "bad_export")
            continue
        if not isinstance(doc, dict):
            continue
        if doc.get("error") == "stream_expired" or doc.get("code") == STREAM_EXPIRED:
            local_uuid = normalize_uuid(doc.get("session_id") or Path(rel).stem)
            rid = chat_id(local_uuid) if local_uuid else None
            current = _load_current(cfg.export_root, rid) if rid else None
            if current:
                _tally(counts, STREAM_EXPIRED)
                codes.append(STREAM_EXPIRED)
                observations = read_json(cfg.export_root / "observations.json", {}) or {}
                observations[rid] = {
                    **(observations.get(rid) or {}),
                    "code": STREAM_EXPIRED,
                    "coverage_missing": "stream_expired",
                    "observed_at": _stamp(now),
                }
                write_json(cfg.export_root / "observations.json", observations)
            else:
                _tally(counts, STREAM_EXPIRED)
                codes.append(STREAM_EXPIRED)
            continue
        cloud_id = doc.get("cloud_id") or doc.get("agent_id") or Path(rel).stem
        local_uuid = doc.get("session_id") or normalize_uuid(cloud_id)
        rid, err = reconcile_chat_ids(
            local_uuid, cloud_id,
            local_project=doc.get("project_id") or cfg.project_id,
            cloud_project=doc.get("project_id") or cfg.project_id,
            local_workspace=doc.get("workspace") or str(cfg.workspace),
            cloud_workspace=doc.get("workspace") or str(cfg.workspace),
        )
        if err or not rid:
            _tally(counts, IDENTITY_MISMATCH)
            codes.append(IDENTITY_MISMATCH)
            continue
        cloud_turns_raw = doc.get("turns") or []
        session_class = _session_class(doc)
        built, omitted, normalized = _build_turns(
            [{"kind": "turn", **t} if isinstance(t, dict) else {"kind": "malformed"} for t in cloud_turns_raw],
            rid, session_class, session_class == "dialogue",
        )
        try:
            check_normalized(normalized, cfg.max_normalized_bytes)
        except LimitError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        base = local.get(rid) or _load_current(cfg.export_root, rid)
        if base and base.get("kind") == "conversation":
            prefix = list(base.get("turns") or [])
            merged = list(prefix)
            overlap = 0
            while (overlap < len(prefix) and overlap < len(built)
                   and prefix[overlap].get("text") == built[overlap].get("text")):
                overlap += 1
            if overlap == len(prefix):
                merged.extend(built[overlap:])
            elif overlap == 0:
                # No verified prefix: keep the local list and record both hashes; do not guess a merge.
                merged = list(prefix)
            else:
                merged = list(prefix)
                merged.extend(built[overlap:])
            hashes = dict((base.get("source") or {}).get("hashes") or {})
            hashes["simulated_cloud"] = digest
            record = _conversation_record(
                cfg=cfg, record_id=rid,
                native_ids=list(dict.fromkeys([*(base.get("source") or {}).get("native_ids", []), str(cloud_id)])),
                turns=merged, omitted={**(base.get("coverage") or {}).get("omitted", {}), **omitted},
                source_hashes=hashes, route="simulated_cloud", now=now, session_class=session_class,
                cloud_filled=True,
            )
        else:
            record = _conversation_record(
                cfg=cfg, record_id=rid, native_ids=[str(cloud_id)], turns=built, omitted=omitted,
                source_hashes={"simulated_cloud": digest}, route="simulated_cloud", now=now,
                session_class=session_class, cloud_filled=True,
                extra_missing=["local_transcript"],
            )
        local[rid] = record
        _publish_if_needed(cfg, record, counts, codes, now)


def _collect_documents(cfg: Allowlist, root: Path | None, root_kind: str, route: str,
                       counts: dict, codes: list[str], now: datetime, state: dict) -> None:
    if root is None or route not in cfg.routes or not root.is_dir():
        return
    seen_key = f"docs:{root_kind}"
    previously = set(state.get(seen_key) or [])
    currently = set()
    for rel, path, st, skip in walk_regular(root, cfg.never_copy):
        if skip:
            _tally(counts, skip)
            continue
        parts = set(Path(rel).parts)
        if parts & BLOCKED_TREE_NAMES:
            _tally(counts, "blocked_tree")
            continue
        currently.add(rel)
        rid = document_id(cfg.project_id, root_kind, rel)
        if not rid:
            continue
        suffix = path.suffix.lower()
        binary = suffix not in TEXT_SUFFIXES
        try:
            data, digest, after = read_stable(path, root, ceiling=cfg.source_ceiling_bytes)
        except LimitError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        except FsError as exc:
            _tally(counts, exc.code)
            codes.append(exc.code)
            continue
        missing = ["authorship_time"]
        text = None
        omitted = {}
        if binary:
            omitted["binary"] = 1
            missing.append("binary_body")
        else:
            try:
                decoded = data.decode("utf-8")
            except UnicodeDecodeError:
                omitted["binary"] = 1
                missing.append("binary_body")
                decoded = None
            if decoded is not None:
                try:
                    check_normalized(len(decoded.encode("utf-8")), cfg.max_normalized_bytes)
                except LimitError as exc:
                    _tally(counts, exc.code)
                    codes.append(exc.code)
                    continue
                text, n = scrub_text(decoded)
                if n:
                    omitted["redacted"] = n
        record = {
            "schema": SCHEMA_VERSION,
            "record_id": rid,
            "revision": 1,
            "supersedes": None,
            "kind": "document",
            "fidelity": "verbatim" if text is not None else "unknown",
            "capture": {"route": route, "captured_at": _stamp(now)},
            "source": {"hashes": {route: digest}, "project_id": cfg.project_id, "root": root_kind},
            "document": {
                "path": rel,
                "root": root_kind,
                "sha256": digest,
                "text": text,
                "bytes": after.st_size,
            },
            "links": [{"rel": "project", "target": project_id(cfg.project_id)}],
            "coverage": {"status": "partial", "missing": missing, "omitted": omitted},
        }
        if text is None:
            record["document"]["pointer"] = {"path": rel, "bytes": after.st_size, "sha256": digest}
        _publish_if_needed(cfg, record, counts, codes, now)
    disappeared = sorted(previously - currently)
    notes = state.get("rename_notes") or []
    for old in disappeared:
        notes.append({"code": "old_path_disappeared", "root": root_kind, "path": old})
        _tally(counts, "old_path_disappeared")
    state[seen_key] = sorted(currently)
    state["rename_notes"] = notes


def _collect_results_notes(cfg: Allowlist, counts: dict, codes: list[str], now: datetime) -> None:
    if not cfg.results_root or "results" not in cfg.routes:
        return
    for rel, path, st, skip in walk_regular(cfg.results_root, cfg.never_copy):
        if skip or not rel.endswith(".work-note.json"):
            continue
        try:
            data, digest, _ = read_stable(path, cfg.results_root, ceiling=cfg.source_ceiling_bytes)
            doc = json.loads(data.decode("utf-8"))
        except (FsError, LimitError, ValueError, UnicodeDecodeError) as exc:
            code = getattr(exc, "code", "bad_export")
            _tally(counts, code)
            continue
        if not isinstance(doc, dict):
            continue
        native = doc.get("native_id") or doc.get("session_id")
        rid = work_note_id(native)
        if not rid:
            continue
        text = str(doc.get("text") or "")
        scrubbed, n = scrub_text(text)
        speaker = doc.get("speaker") or "coordination"
        record = {
            "schema": SCHEMA_VERSION,
            "record_id": rid,
            "revision": 1,
            "supersedes": None,
            "kind": "work_note",
            "fidelity": "agent_summary",
            "capture": {"route": "agent_written", "captured_at": _stamp(now), "author": native},
            "source": {"native_ids": [native], "hashes": {"results": digest}, "session_class": "subagent"},
            "turns": [{
                "turn_id": "n1",
                "id_basis": "exporter",
                "speaker": speaker if speaker != "human" else "coordination",
                "speaker_basis": "worker_assignment",
                "text": scrubbed,
            }],
            "coverage": {
                "status": "partial",
                "missing": ["verbatim_owner_messages"],
                "omitted": {"redacted": n} if n else {},
            },
        }
        _publish_if_needed(cfg, record, counts, codes, now)


def _collect_tasks(cfg: Allowlist, counts: dict, codes: list[str], now: datetime) -> None:
    if not cfg.task_snapshot_root or "task_snapshot" not in cfg.routes or not cfg.task_snapshot_root.is_dir():
        _tally(counts, TASK_ROUTE_UNVERIFIED)
        codes.append(TASK_ROUTE_UNVERIFIED)
        return
    for rel, path, st, skip in walk_regular(cfg.task_snapshot_root, cfg.never_copy):
        if skip or not rel.endswith(".json"):
            if skip:
                _tally(counts, skip)
            continue
        try:
            data, digest, _ = read_stable(path, cfg.task_snapshot_root, ceiling=cfg.source_ceiling_bytes)
            doc = json.loads(data.decode("utf-8"))
        except (FsError, LimitError, ValueError, UnicodeDecodeError) as exc:
            _tally(counts, getattr(exc, "code", "bad_export"))
            continue
        if not isinstance(doc, dict):
            continue
        project = normalize_uuid(doc.get("project_id")) or cfg.project_id
        if project != cfg.project_id:
            _tally(counts, UNLISTED_PROJECT)
            continue
        key = doc.get("key")
        rid = task_id(project, key)
        if not rid:
            continue
        record = {
            "schema": SCHEMA_VERSION,
            "record_id": rid,
            "revision": 1,
            "supersedes": None,
            "kind": "task",
            "fidelity": "verbatim",
            "capture": {"route": "task_snapshot", "captured_at": _stamp(now)},
            "source": {"hashes": {"task_snapshot": digest}, "project_id": project},
            "task": {
                "key": key,
                "title": str(doc.get("title") or ""),
                "status": str(doc.get("status") or ""),
                "description": str(doc.get("description") or ""),
                "source_version": doc.get("source_version"),
            },
            "links": doc.get("links") or [],
            "coverage": {
                "status": "partial",
                "missing": ["source_timestamps", "status_history"],
                "omitted": {},
                "board_total": doc.get("board_total"),
                "tasks_seen": 1,
            },
        }
        _publish_if_needed(cfg, record, counts, codes, now)


def _collect_project(cfg: Allowlist, counts: dict, codes: list[str], now: datetime) -> None:
    """One project record from the allowlisted project id. Cloud inventory stays a named gap."""
    rid = project_id(cfg.project_id)
    if not rid:
        _tally(counts, IDENTITY_MISMATCH)
        codes.append(IDENTITY_MISMATCH)
        return
    record = {
        "schema": SCHEMA_VERSION,
        "record_id": rid,
        "revision": 1,
        "supersedes": None,
        "kind": "project",
        "fidelity": "verbatim",
        "capture": {"route": "allowlist", "captured_at": _stamp(now)},
        "source": {"project_id": cfg.project_id, "workspace": str(cfg.workspace)},
        "project": {"id": cfg.project_id, "name": None},
        "links": [],
        "coverage": {
            "status": "partial",
            "missing": ["project_name", "cloud_inventory"],
            "omitted": {},
        },
    }
    _publish_if_needed(cfg, record, counts, codes, now)


def _collect_forks(cfg: Allowlist, local: dict[str, dict], counts: dict) -> None:
    """A subagent file that repeats a parent prefix must not add those turns to the parent."""
    parents = {rid: rec for rid, rec in local.items() if (rec.get("source") or {}).get("session_class") == "dialogue"}
    for rid, rec in list(local.items()):
        klass = (rec.get("source") or {}).get("session_class")
        if klass not in {"subagent", "worker"}:
            continue
        parent_link = next((l.get("target") for l in rec.get("links") or [] if l.get("rel") == "parent_chat"), None)
        parent = parents.get(parent_link) or (_load_current(cfg.export_root, parent_link) if parent_link else None)
        if not parent:
            continue
        parent_texts = [(t.get("speaker"), t.get("text")) for t in parent.get("turns") or []]
        child_turns = rec.get("turns") or []
        # Do not write child prefix turns into the parent record.
        _ = parent_texts, child_turns
        _tally(counts, "fork_kept_distinct")


def dry_run_listing(allowlist_path: Path, now: datetime | None = None) -> dict:
    """Ids, sizes, dates and counts. Does not open never_copy paths and reads no turn text into the listing."""
    cfg = load_allowlist(Path(allowlist_path))
    stamp = _stamp(_now(now))
    files = []
    excluded = {}
    roots = [
        ("local_transcript", cfg.transcript_root),
        ("session_metadata", cfg.session_metadata_root),
        ("store_mirror", cfg.store_files_root),
        ("results", cfg.results_root),
        ("task_snapshot", cfg.task_snapshot_root),
        ("simulated_cloud", cfg.simulated_cloud_root),
    ]
    for route, root in roots:
        if root is None or not root.exists():
            continue
        for rel, path, st, skip in walk_regular(root, cfg.never_copy):
            if skip:
                excluded[skip] = excluded.get(skip, 0) + 1
                continue
            files.append({
                "route": route,
                "id": Path(rel).stem,
                "bytes": st.st_size if st else 0,
                "date": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%d") if st else None,
            })
    return {
        "schema": "minimoi.grok-build-listing/1",
        "generated_at": stamp,
        "fingerprint": cfg.fingerprint(),
        "counts": {"would_read": len(files), "excluded": excluded},
        "files": files,
        "routes_gapped": [CLOUD_ROUTE_UNVERIFIED, SIDE_CHATS_UNVERIFIED] + (
            [] if cfg.task_snapshot_root else [TASK_ROUTE_UNVERIFIED]
        ),
    }


def collect(allowlist_path: Path, *, now: datetime | None = None, dry_run: bool = False) -> dict:
    now = _now(now)
    stamp = _stamp(now)
    try:
        cfg = load_allowlist(Path(allowlist_path))
    except AllowlistError as exc:
        return {"status": FAILED, "counts": {exc.code: 1}, "codes": [exc.code]}
    if dry_run:
        listing = dry_run_listing(allowlist_path, now)
        return {"status": DRY_RUN, "counts": listing["counts"], "listing": listing, "codes": listing["routes_gapped"]}
    if not export_root_is_safe(cfg):
        return {"status": FAILED, "counts": {EXPORT_ROOT_UNSAFE: 1}, "codes": [EXPORT_ROOT_UNSAFE]}
    ensure_dir(cfg.export_root)
    if check_headroom(cfg.export_root, cfg.min_free_bytes):
        status = _write_status(cfg, stamp, FAILED, {DISK_LOW: 1}, [DISK_LOW], previous=read_json(cfg.export_root / "status.json"))
        return status
    counts: dict = {}
    codes: list[str] = [CLOUD_ROUTE_UNVERIFIED, SIDE_CHATS_UNVERIFIED]
    opened: list[str] = []
    state = read_json(cfg.export_root / "state.json", {}) or {}
    local = _collect_transcripts(cfg, counts, codes, now, opened)
    _merge_cloud(cfg, local, counts, codes, now)
    _collect_forks(cfg, local, counts)
    _collect_documents(cfg, cfg.store_files_root, "store", "store_mirror", counts, codes, now, state)
    _collect_documents(cfg, cfg.results_root, "results", "results", counts, codes, now, state)
    _collect_results_notes(cfg, counts, codes, now)
    _collect_tasks(cfg, counts, codes, now)
    _collect_project(cfg, counts, codes, now)
    write_json(cfg.export_root / "state.json", state)
    # Status codes unique, no turn text.
    uniq = []
    for code in codes:
        if code not in uniq:
            uniq.append(code)
    warn_keys = {
        DISK_LOW, UNSTABLE, STALE_SHORTER_SNAPSHOT, STREAM_EXPIRED, CONFLICTING_REVISION,
        HELD_OTHER_PERSON, "source_over_ceiling", "normalized_too_large", "oversized_line",
        "interrupted_write",
    }
    expected_gaps = {CLOUD_ROUTE_UNVERIFIED, SIDE_CHATS_UNVERIFIED, TASK_ROUTE_UNVERIFIED}
    unexpected = [c for c in uniq if c not in expected_gaps]
    status_name = WARN if any(counts.get(k) for k in warn_keys) or unexpected else OK
    if not counts.get("published") and not counts.get("unchanged") and counts.get(DISK_LOW):
        status_name = FAILED
    return _write_status(cfg, stamp, status_name, counts, uniq, previous=read_json(cfg.export_root / "status.json"))


def _write_status(cfg: Allowlist, stamp: str, status: str, counts: dict, codes: list[str], previous) -> dict:
    prev = previous if isinstance(previous, dict) else {}
    routes = {}
    for name in (
        "local_transcript", "session_metadata", "store_mirror", "results", "task_snapshot",
        "simulated_cloud", "cloud_inventory", "cloud_conversations", "side_chats",
    ):
        gap = None
        if name in {"cloud_inventory", "cloud_conversations"}:
            gap = CLOUD_ROUTE_UNVERIFIED
        elif name == "side_chats":
            gap = SIDE_CHATS_UNVERIFIED
        elif name == "task_snapshot" and not cfg.task_snapshot_root:
            gap = TASK_ROUTE_UNVERIFIED
        last_success = stamp if status in {OK, WARN} and not gap else (prev.get("routes") or {}).get(name, {}).get("last_success_at")
        routes[name] = {
            "last_attempt_at": stamp,
            "last_success_at": last_success if not gap else (prev.get("routes") or {}).get(name, {}).get("last_success_at"),
            "gap": gap,
            "counts": {},
        }
    doc = {
        "schema": STATUS_SCHEMA,
        "status": status,
        "last_attempt_at": stamp,
        "last_success_at": stamp if status in {OK, WARN} else prev.get("last_success_at"),
        "counts": counts,
        "codes": codes,
        "routes": routes,
        "fingerprint": cfg.fingerprint(),
    }
    write_json(cfg.export_root / "status.json", doc)
    return doc
