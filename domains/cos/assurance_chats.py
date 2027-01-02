"""Server-owned label for chats created by the Service Assurance worker.

The conversation contract does not admit an extra field. The label lives beside
the conversation and is written only after a signed assurance subject. A title
never creates it.
"""
from __future__ import annotations

import re
from pathlib import Path

from core import durable_files as fsio

PREFIX = "assurance:"
WORKER = "assurance-worker"
RUN_QUERY = "assurance_run"
_RUN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def subject_for(principal: str = WORKER) -> str:
    return PREFIX + principal


def principal_of(subject) -> str | None:
    if not isinstance(subject, str) or not subject.startswith(PREFIX):
        return None
    name = subject[len(PREFIX):]
    return name or None


def _path(root: Path, conversation_id: str) -> Path:
    return Path(root) / "assurance" / (conversation_id + ".json")


def valid_run(run) -> bool:
    return isinstance(run, str) and bool(_RUN.fullmatch(run))


def mark(root: Path, conversation_id: str, principal: str, run: str) -> None:
    if not conversation_id or not principal or not valid_run(run):
        raise ValueError("assurance chat label needs a conversation, a principal and a run")
    folder = Path(root) / "assurance"
    fsio.ensure_dir(folder)
    fsio.write_doc(_path(root, conversation_id), {
        "principal": principal, "conversation_id": conversation_id, "run": run,
    })


def label_of(root: Path, conversation_id: str) -> dict | None:
    doc = fsio.read_doc(_path(root, conversation_id))
    return doc if isinstance(doc, dict) else None


def owned_by(root: Path, conversation_id: str, principal: str, run: str | None = None) -> bool:
    doc = label_of(root, conversation_id)
    if not doc or doc.get("principal") != principal:
        return False
    if run is None:
        return False
    return doc.get("run") == run


def labelled_ids(root: Path) -> set[str]:
    folder = Path(root) / "assurance"
    if not folder.is_dir():
        return set()
    found = set()
    for path in folder.glob("*.json"):
        doc = fsio.read_doc(path)
        if isinstance(doc, dict) and isinstance(doc.get("conversation_id"), str):
            found.add(doc["conversation_id"])
    return found


def run_ids(root: Path, principal: str, run: str) -> list[str]:
    if not principal or not valid_run(run):
        return []
    folder = Path(root) / "assurance"
    if not folder.is_dir():
        return []
    found = []
    for path in folder.glob("*.json"):
        doc = fsio.read_doc(path)
        if isinstance(doc, dict) and doc.get("principal") == principal and doc.get("run") == run:
            cid = doc.get("conversation_id")
            if isinstance(cid, str):
                found.append(cid)
    return found
