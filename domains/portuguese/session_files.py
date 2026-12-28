"""Conversas per-user history for INIT-2026-0036 Language with display-only limits."""
from contextlib import contextmanager
from pathlib import Path
import threading

from core.durable_files import FILE_MODE
from core.domain_operations.session_files import read_document, session_lock, write_document


_APPEND = threading.Lock()


@contextmanager
def history_lock(path):
    """Serialize threads and processes on the same sidecar as the retention writer."""
    with _APPEND, session_lock(path.parent, path.name, hidden=False):
        yield


def history_path(root: Path, user_id) -> Path:
    """Use the existing Conversas filename. Partner callers must first prove numeric identity."""
    key = str(user_id) if user_id is not None else "anonymous"
    return root / "conversas_sessions" / f"user_{key}.json"


def history(path: Path) -> dict:
    """Initialize only a missing history. Refuse malformed data before a replacement."""
    try:
        data = read_document(path)
    except FileNotFoundError:
        return {"sessions": []}
    rows = data.get("sessions")
    expired = data.get("expired_partner_operations", [])
    if (not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows)
            or not isinstance(expired, list) or not all(
                isinstance(op, str) or (isinstance(op, dict) and set(op) == {"partner", "operation_id"}
                                        and op["partner"] in ("cos", "mc") and isinstance(op["operation_id"], str))
                for op in expired)):
        raise ValueError("Invalid Conversas history")
    return data


def append_locked(path: Path, data: dict, row: dict):
    """Retain every session. Only page readers may limit the displayed rows."""
    data["sessions"].append(row)
    write_document(path, data, mode=FILE_MODE)


def append_session(path: Path, row: dict):
    """Append a page session without losing concurrent partner writes. Publishes no activity."""
    with history_lock(path):
        append_locked(path, history(path), row)
