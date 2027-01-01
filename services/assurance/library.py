"""Resolve operator-pinned fixture ids. No caller paths or commands."""

import re
from pathlib import Path

from .case import load_case_path
from .constants import FIXTURE_ID_PATTERN, admitted_digest
from .errors import RejectedInput

_FIXTURE_ID = re.compile(FIXTURE_ID_PATTERN)


def resolve_fixture(library_dir, fixture_id):
    if not isinstance(fixture_id, str) or not _FIXTURE_ID.fullmatch(fixture_id):
        raise RejectedInput("bad_fixture_id", "fixture_id is not an approved token")
    root = Path(library_dir).resolve()
    if not root.is_dir():
        raise RejectedInput("library_missing", "operator library is not a directory")
    path = (root / (fixture_id + ".json")).resolve()
    if path.parent != root:
        raise RejectedInput("path_escape", "fixture_id must stay inside the operator library")
    if not path.is_file():
        raise RejectedInput("unknown_fixture", "fixture is not in the operator library", {"fixture_id": fixture_id})
    loaded = load_case_path(path)
    case = loaded["case"]
    if admitted_digest(case.get("scenario"), case.get("edition")) is None:
        raise RejectedInput("fixture_not_pinned", "library fixture is not an admitted scenario edition")
    if case.get("case_id") != fixture_id:
        raise RejectedInput("fixture_id_mismatch", "library filename must match case_id")
    return path, loaded
