"""The one list of MiniMoi names (INIT-2026-0037, specs/names-and-ids.md).

Lookups refuse an unknown name. They grant no rights. The file holds no secrets,
host names or addresses: the repository is public. Nothing here decides access.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

LIST_PATH = Path(__file__).with_name("names.json")
REPO = Path(__file__).resolve().parents[1]

# Places the build brief named as a start, not a complete list.
DIFFERENCE_START = (
    "core/agent_requests/connection.py",
    "core/mc_delegation_dispatcher/relay.py",
    "core/mc_delegation_dispatcher/store.py",
    "core/mc_delegation_dispatcher/snapshot.py",
    "core/mc_delegation_runner/envelope.py",
    "core/mc_notes/register.py",
    "core/mc_tools/service.py",
    "core/domain_api/contract.py",
    "contracts/partnership/v1",
    "contracts/cos/v1",
    "scripts/operations/mm13_production/seats.production.json",
)

# Short lists that exist on purpose (who a connection, envelope or notes file admits).
PURPOSEFUL_SHORT = frozenset({
    "core/agent_requests/connection.py",
    "core/mc_delegation_dispatcher/relay.py",
    "core/mc_delegation_dispatcher/store.py",
    "core/mc_delegation_runner/envelope.py",
    "core/mc_notes/register.py",
})

# Files whose seat names are compared to the list even when the short list is not on purpose.
SEATS_COMPARE = PURPOSEFUL_SHORT | {
    "scripts/operations/mm13_production/seats.production.json",
}


class UnknownName(ValueError):
    """A name that is not on the list. ``code`` is the refusal; the name is not echoed."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class SettingsDisagree(ValueError):
    """Host installation settings do not match the list. Does not print their values."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _load() -> dict:
    return json.loads(LIST_PATH.read_text(encoding="utf-8"))


def list_data() -> dict:
    """The list as loaded. Callers must not treat it as a grant of rights."""
    return _load()


def caller_kinds() -> frozenset[str]:
    """Guarantees the listed kinds of caller. Grants no rights."""
    return frozenset(_load()["caller_kinds"])


def seats() -> frozenset[str]:
    """Guarantees the listed seats. Grants no rights."""
    return frozenset(_load()["seats"])


def principal() -> str:
    """Guarantees the listed principal. Distinct from the seat ``owner``."""
    return _load()["principal"]


def environments() -> frozenset[str]:
    """Guarantees the listed environments. Grants no rights."""
    return frozenset(_load()["environments"])


def installations() -> frozenset[str]:
    """Guarantees the listed installation words. Grants no rights."""
    return frozenset(_load()["installations"])


def domains() -> frozenset[str]:
    """Guarantees the listed domains. Grants no rights."""
    return frozenset(_load()["domains"])


def kinds() -> dict:
    """Guarantees the listed kinds of thing, keyed without the hyphen."""
    return dict(_load()["kinds"])


def kind_codes() -> frozenset[str]:
    """Kind keys without the hyphen, e.g. ``act``."""
    return frozenset(_load()["kinds"])


def require_caller_kind(name: str) -> str:
    """Return ``name`` if it is a listed kind of caller. Refuses anything else."""
    if not isinstance(name, str) or name not in caller_kinds():
        raise UnknownName("unknown_caller_kind")
    return name


def require_seat(name: str) -> str:
    """Return ``name`` if it is a listed seat. Refuses unknowns and old spellings."""
    if not isinstance(name, str) or name not in seats():
        raise UnknownName("unknown_seat")
    return name


def require_principal(name: str) -> str:
    """Return ``name`` if it is the listed principal. Refuses the seat ``owner`` as a stand-in."""
    if not isinstance(name, str) or name != principal():
        raise UnknownName("unknown_principal")
    return name


def require_environment(name: str) -> str:
    """Return ``name`` if it is a listed environment. Refuses anything else."""
    if not isinstance(name, str) or name not in environments():
        raise UnknownName("unknown_environment")
    return name


def require_installation(name: str) -> str:
    """Return ``name`` if it is a listed installation word. Refuses thread namespaces that are not that word."""
    if not isinstance(name, str) or name not in installations():
        raise UnknownName("unknown_installation")
    return name


def require_domain(name: str) -> str:
    """Return ``name`` if it is a listed domain. Refuses anything else."""
    if not isinstance(name, str) or name not in domains():
        raise UnknownName("unknown_domain")
    return name


def require_kind(name: str) -> dict:
    """``name`` is the kind key (``act``) or its code (``act-``)."""
    key = _kind_key(name)
    data = kinds()
    if key not in data:
        raise UnknownName("unknown_kind")
    return data[key]


def read_old_spelling(name: str) -> dict:
    """Understood when read, never written. Unknown old spellings are refused."""
    mapping = _load()["old_spellings"]
    if not isinstance(name, str) or name not in mapping:
        raise UnknownName("unknown_old_spelling")
    return dict(mapping[name])


def thread_name(installation: str, environment: str) -> str | None:
    """The work-thread namespace for this installation and environment.

    ``None`` means none was found in the code; this module does not invent one.
    """
    inst = require_installation(installation)
    env = require_environment(environment)
    return _load()["installations"][inst]["thread_names"][env]


def _thread_names_for(installation: str) -> set[str]:
    return {v for v in _load()["installations"][installation]["thread_names"].values() if v}


def _installation_from_thread_name(thread: str, environment: str | None) -> str | None:
    matches: list[str] = []
    for inst, data in _load()["installations"].items():
        mapping = data["thread_names"]
        if environment is not None:
            if mapping.get(environment) == thread:
                matches.append(inst)
        elif thread == inst or thread in {v for v in mapping.values() if v}:
            matches.append(inst)
    if len(matches) == 1:
        return matches[0]
    return None


def check_installation_settings(
    *,
    minimoi_installation: str | None = None,
    minimoi_installation_id: str | None = None,
    seats_installation: str | None = None,
    environment: str | None = None,
    work_threads: str | None = None,
) -> str:
    """Refuse host settings that disagree with the list. Returns the installation word.

    The three named settings need not be the same string. ``MINIMOI_INSTALLATION`` is
    the installation word. The seats file's ``installation`` is the work-thread
    namespace for that environment (``production`` on prod, ``staging`` on staging).
    ``MINIMOI_INSTALLATION_ID`` is accepted only when it is a listed installation
    word; other identifiers (lab SSM namespaces) disagree with this list. Nothing
    calls this yet. Grants no rights. Never prints setting values.
    """
    if environment is not None:
        require_environment(environment)

    word: str | None = None
    if minimoi_installation:
        if minimoi_installation not in installations():
            raise SettingsDisagree("settings_disagree")
        word = minimoi_installation

    if minimoi_installation_id:
        if minimoi_installation_id not in installations():
            raise SettingsDisagree("settings_disagree")
        if word is None:
            word = minimoi_installation_id
        elif word != minimoi_installation_id:
            raise SettingsDisagree("settings_disagree")

    if seats_installation:
        if word is None:
            inferred = _installation_from_thread_name(seats_installation, environment)
            if inferred is None:
                raise SettingsDisagree("settings_disagree")
            word = inferred
        elif environment is not None:
            expected = thread_name(word, environment)
            if expected is None or seats_installation != expected:
                raise SettingsDisagree("settings_disagree")
        elif seats_installation not in (_thread_names_for(word) | {word}):
            raise SettingsDisagree("settings_disagree")

    if work_threads:
        if word is None:
            inferred = _installation_from_thread_name(work_threads, environment)
            if inferred is None:
                raise SettingsDisagree("settings_disagree")
            word = inferred
        else:
            expected = thread_name(word, environment or "prod")
            if expected is None or work_threads != expected:
                raise SettingsDisagree("settings_disagree")

    if word is None:
        raise SettingsDisagree("settings_disagree")
    return word


def _kind_key(name: str) -> str:
    if not isinstance(name, str) or not name:
        return ""
    return name[:-1] if name.endswith("-") else name


def _string_constants(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.add(node.value)
    return found


def _json_strings(value, into: set[str]) -> None:
    if isinstance(value, str):
        into.add(value)
    elif isinstance(value, dict):
        for k, v in value.items():
            if isinstance(k, str):
                into.add(k)
            _json_strings(v, into)
    elif isinstance(value, list):
        for item in value:
            _json_strings(item, into)


def _collect_from_path(path: Path) -> set[str]:
    found: set[str] = set()
    if path.is_dir():
        for child in sorted(path.rglob("*")):
            if child.is_file() and child.suffix in {".py", ".json"}:
                found |= _collect_from_path(child)
        return found
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".py":
        try:
            found = _string_constants(ast.parse(text))
        except SyntaxError:
            return found
    elif path.suffix == ".json":
        try:
            _json_strings(json.loads(text), found)
        except json.JSONDecodeError:
            return found
    return found


def differences(root: Path | None = None) -> list[dict]:
    """Read the named places and report each difference from the list. Never fails the build."""
    base = Path(root) if root is not None else REPO
    listed = seats() | caller_kinds() | environments() | installations() | domains() | {principal()}
    listed |= {f"{k}-" for k in kind_codes()}
    listed |= set(_load()["old_spellings"])
    rows: list[dict] = []
    for rel in DIFFERENCE_START:
        path = base / rel
        if not path.exists():
            rows.append({"path": rel, "kind": "missing_path", "names": [], "note": "path not in this tree"})
            continue
        names = {n for n in _collect_from_path(path) if _looks_like_name(n)}
        extra = sorted(names - listed)
        missing_seats = sorted(seats() - names) if rel in SEATS_COMPARE else []
        missing_envs = sorted(environments() - names) if rel in {
            "core/domain_api/contract.py",
            "core/mc_delegation_runner/envelope.py",
        } else []
        note = "short on purpose" if rel in PURPOSEFUL_SHORT else ""
        if extra or missing_seats or missing_envs:
            rows.append({
                "path": rel,
                "kind": "difference",
                "extra": extra,
                "seats_not_in_file": missing_seats,
                "environments_not_in_file": missing_envs,
                "note": note,
            })
    return rows


# Identity-like words the start files use that may sit beside the list.
_INTERESTING = frozenset({
    "robert", "owner", "mc", "cos", "codex", "grok", "apprentice", "ea", "merger",
    "claude-code", "fakework", "fakecli", "platform", "worker-a", "observer",
    "prod", "dev", "staging", "production", "person", "agent", "program",
    "german", "portuguese", "curator", "guild", "records", "reader",
    "master-craftsman",
})


def _looks_like_name(value: str) -> bool:
    if not isinstance(value, str) or not value or len(value) > 40:
        return False
    listed = seats() | caller_kinds() | environments() | installations() | domains() | {principal()}
    return value in listed or value in _INTERESTING


def format_differences(rows: list[dict]) -> str:
    if not rows:
        return "no differences from the start paths\n"
    lines = ["name differences (read only; not faults when the list is short on purpose)", ""]
    for row in rows:
        extra = ", ".join(row.get("extra") or []) or "-"
        missing = ", ".join(row.get("seats_not_in_file") or []) or "-"
        missing_envs = ", ".join(row.get("environments_not_in_file") or []) or "-"
        note = row.get("note") or ""
        lines.append(f"{row['path']}")
        lines.append(f"  extra: {extra}")
        lines.append(f"  seats on the list not in this file: {missing}")
        if row.get("environments_not_in_file"):
            lines.append(f"  environments on the list not in this file: {missing_envs}")
        if note:
            lines.append(f"  note: {note}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"differences", "report"}:
        text = format_differences(differences())
        sys.stdout.write(text)
        return 0
    sys.stdout.write("usage: python -m core.names differences\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
