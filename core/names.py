"""The one list of MiniMoi names (INIT-2026-0037, specs/names-and-ids.md).

Lookups refuse an unknown name. They grant no rights. The file holds no secrets,
host names or addresses: the repository is public. Nothing here decides access.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

LIST_PATH = Path(__file__).with_name("names.json")
REPO = Path(__file__).resolve().parents[1]

# Places the build brief named as a start. The report then discovers further
# declarations under DISCOVER_ROOTS. The list itself is not compared to itself.
DIFFERENCE_START = (
    "core/agent_requests/connection.py",
    "core/mc_delegation_dispatcher/relay.py",
    "core/mc_delegation_dispatcher/store.py",
    "core/mc_delegation_dispatcher/snapshot.py",
    "core/mc_delegation_runner/envelope.py",
    "core/mc_notes/register.py",
    "core/mc_tools/service.py",
    "core/domain_api/contract.py",
    "core/domain_api/auth.py",
    "contracts/partnership/v1",
    "contracts/cos/v1",
    "scripts/operations/mm13_production/seats.production.json",
)
DISCOVER_ROOTS = ("core", "contracts", "scripts/operations")
_SKIP_DISCOVER = frozenset({"core/names.py", "core/names.json"})

# Short lists that exist on purpose (who a connection, envelope or notes file admits).
PURPOSEFUL_SHORT = frozenset({
    "core/agent_requests/connection.py",
    "core/mc_delegation_dispatcher/relay.py",
    "core/mc_delegation_dispatcher/store.py",
    "core/mc_delegation_runner/envelope.py",
    "core/mc_notes/register.py",
})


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


def _namespace_pairs(namespace: str) -> set[tuple[str, str]]:
    """(installation, environment) pairs whose thread name is ``namespace``."""
    found: set[tuple[str, str]] = set()
    for inst, data in _load()["installations"].items():
        for env, name in data["thread_names"].items():
            if name == namespace:
                found.add((inst, env))
    return found


def _present(value: str | None) -> str | None:
    if value is None or value == "":
        return None
    return value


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
    the installation word. The seats file's ``installation`` and work-threads namespace
    are thread names for one environment (``production`` on prod, ``staging`` on staging).
    When environment is omitted, those namespaces are resolved together: the same
    mapping is accepted, and two namespaces that imply different environments are
    refused. Work threads are never assumed to be prod. ``MINIMOI_INSTALLATION_ID``
    is accepted only when it is a listed installation word; other identifiers (lab
    SSM namespaces) disagree with this list. Nothing calls this yet. Grants no
    rights. Never prints setting values.
    """
    if environment is not None:
        require_environment(environment)

    word: str | None = None
    if _present(minimoi_installation):
        if minimoi_installation not in installations():
            raise SettingsDisagree("settings_disagree")
        word = minimoi_installation

    if _present(minimoi_installation_id):
        if minimoi_installation_id not in installations():
            raise SettingsDisagree("settings_disagree")
        if word is None:
            word = minimoi_installation_id
        elif word != minimoi_installation_id:
            raise SettingsDisagree("settings_disagree")

    namespaces = [n for n in (_present(seats_installation), _present(work_threads)) if n]

    if environment is not None:
        if word is None:
            inferred: set[str] = set()
            for ns in namespaces:
                matches = {inst for inst, env in _namespace_pairs(ns) if env == environment}
                if len(matches) != 1:
                    raise SettingsDisagree("settings_disagree")
                inferred |= matches
            if len(inferred) != 1:
                raise SettingsDisagree("settings_disagree")
            word = next(iter(inferred))
        expected = thread_name(word, environment)
        for ns in namespaces:
            if expected is None or ns != expected:
                raise SettingsDisagree("settings_disagree")
        if word is None:
            raise SettingsDisagree("settings_disagree")
        return word

    if not namespaces:
        if word is None:
            raise SettingsDisagree("settings_disagree")
        return word

    common: set[tuple[str, str]] | None = None
    for ns in namespaces:
        pairs = _namespace_pairs(ns)
        if word is not None:
            pairs = {(i, e) for i, e in pairs if i == word}
        if not pairs:
            raise SettingsDisagree("settings_disagree")
        common = pairs if common is None else common & pairs
    if common is None or len(common) != 1:
        raise SettingsDisagree("settings_disagree")
    inst, _env = next(iter(common))
    return inst


def _kind_key(name: str) -> str:
    if not isinstance(name, str) or not name:
        return ""
    return name[:-1] if name.endswith("-") else name


def _const_collection(node: ast.AST) -> list[str] | None:
    """A tuple, list, set or dict of strings. A lone string is a setting, not a name list."""
    if isinstance(node, ast.Constant):
        return None
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        values: list[str] = []
        for elt in node.elts:
            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                values.append(elt.value)
            else:
                return None
        return values
    if isinstance(node, ast.Dict):
        values = []
        for key in node.keys:
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                values.append(key.value)
            else:
                return None
        return values
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"frozenset", "set"}:
        if node.args:
            return _const_collection(node.args[0])
    return None


_SEAT_TOKENS = frozenset({
    "agent", "agents", "actor", "actors", "writer", "writers", "speaker", "speakers",
    "delegate", "names", "login", "participant", "participants", "seat", "seats",
})
_ENV_TOKENS = frozenset({"environment", "environments"})
_DOMAIN_TOKENS = frozenset({"domain", "domains"})
_OTHER_TOKENS = frozenset({"origin", "author", "role", "roles"})
_OTHER_NAMES = frozenset({"TEST_FAMILY", "READ_ROLES"})


def _classify_declaration(name: str) -> str | None:
    short = name.split(":")[-1]
    if short in _OTHER_NAMES or name.endswith("TEST_FAMILY") or name.endswith("READ_ROLES"):
        return "other"
    tokens = {t for t in re.split(r"[^a-z0-9]+", short.lower()) if t}
    if tokens & _DOMAIN_TOKENS:
        return "domains"
    if tokens & _ENV_TOKENS:
        return "environments"
    if tokens & _SEAT_TOKENS:
        return "seats"
    if tokens & _OTHER_TOKENS:
        return "other"
    return None


def _environment_left_name(left: ast.AST) -> str | None:
    """Name of an environment comparison, including ``doc.get("environment")``."""
    if isinstance(left, ast.Name) and left.id == "environment":
        return "environment"
    if isinstance(left, ast.Attribute) and left.attr == "environment":
        return "environment"
    if isinstance(left, ast.Subscript):
        sl = left.slice
        if isinstance(sl, ast.Constant) and sl.value == "environment":
            return "environment"
    if isinstance(left, ast.Call) and isinstance(left.func, ast.Attribute) and left.func.attr == "get" and left.args:
        arg0 = left.args[0]
        if isinstance(arg0, ast.Constant) and arg0.value == "environment":
            return "environment"
    return None


def _py_declarations(tree: ast.AST) -> list[tuple[str, str, list[str]]]:
    found: list[tuple[str, str, list[str]]] = []

    def add(name: str, values: list[str] | None, category: str | None = None) -> None:
        if not values:
            return
        kind = category or _classify_declaration(name)
        if kind is None:
            return
        found.append((name, kind, values))

    for node in tree.body if isinstance(tree, ast.Module) else []:
        if isinstance(node, ast.Assign):
            values = _const_collection(node.value)
            for target in node.targets:
                if isinstance(target, ast.Name):
                    add(target.id, values)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            add(node.target.id, _const_collection(node.value))

    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            args = node.args
            for arg, default in zip(args.args[-len(args.defaults):], args.defaults):
                add(arg.arg, _const_collection(default))
            for arg, default in zip(args.kwonlyargs, args.kw_defaults):
                if default is not None:
                    add(arg.arg, _const_collection(default))
        elif isinstance(node, ast.Compare):
            if _environment_left_name(node.left) != "environment":
                continue
            if not any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
                continue
            for comparator in node.comparators:
                add("environment", _const_collection(comparator), "environments")
    uniq: dict[tuple, tuple[str, str, list[str]]] = {}
    for name, kind, values in found:
        uniq.setdefault((name, kind, tuple(sorted(values))), (name, kind, values))
    return list(uniq.values())


def _json_enum_declarations(value, key: str = "") -> list[tuple[str, str, list[str]]]:
    found: list[tuple[str, str, list[str]]] = []
    if isinstance(value, dict):
        enum = value.get("enum")
        if key and isinstance(enum, list) and enum and all(isinstance(x, str) for x in enum):
            kind = _classify_declaration(key)
            if kind:
                found.append((key, kind, list(enum)))
        for k, v in value.items():
            found.extend(_json_enum_declarations(v, k if isinstance(k, str) else key))
    elif isinstance(value, list):
        for item in value:
            found.extend(_json_enum_declarations(item, key))
    uniq: dict[tuple, tuple[str, str, list[str]]] = {}
    for name, kind, values in found:
        uniq.setdefault((name, kind, tuple(sorted(values))), (name, kind, values))
    return list(uniq.values())


def _seats_file_declarations(data: dict) -> list[tuple[str, str, list[str]]]:
    found: list[tuple[str, str, list[str]]] = []
    participants = data.get("participants")
    if isinstance(participants, dict):
        found.append(("participants", "seats", [k for k in participants if isinstance(k, str)]))
    installation = data.get("installation")
    if isinstance(installation, str):
        found.append(("installation", "other", [installation]))
    return found


def _code_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path] if path.suffix in {".py", ".json"} else []
    if not path.is_dir():
        return []
    found: list[Path] = []
    for child in sorted(path.rglob("*")):
        if not child.is_file() or child.suffix not in {".py", ".json"}:
            continue
        if "__pycache__" in child.parts:
            continue
        found.append(child)
    return found


def _extract_file(path: Path) -> list[tuple[str, str, list[str]]] | str:
    """Return declarations or a problem code: unreadable, unscanned. One file only."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return "unreadable"
    if path.suffix == ".py":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return "unreadable"
        decls = _py_declarations(tree)
        return decls if decls else "unscanned"
    if path.suffix == ".json":
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return "unreadable"
        if path.name.endswith("seats.production.json") or (isinstance(data, dict) and "participants" in data):
            decls = _seats_file_declarations(data)
        else:
            decls = _json_enum_declarations(data)
        return decls if decls else "unscanned"
    return "unscanned"


def _listed_for(category: str) -> set[str]:
    if category == "seats":
        return set(seats())
    if category == "environments":
        return set(environments())
    if category == "domains":
        return set(domains())
    return seats() | caller_kinds() | environments() | installations() | domains() | {principal()}


def _seed_note(rel: str) -> str:
    for short in PURPOSEFUL_SHORT:
        if rel == short or rel.startswith(short.rstrip("/") + "/"):
            return "short on purpose"
    return ""


def _append_file_rows(rows: list[dict], rel: str, path: Path, *, seed: bool) -> str:
    """Add rows for one file. Returns scanned, unreadable, or skipped."""
    extracted = _extract_file(path)
    if extracted == "unreadable":
        rows.append({"path": rel, "kind": "unreadable", "declaration": "", "category": "",
                     "extra": [], "missing": [], "note": "could not read a declaration"})
        return "unreadable"
    if extracted == "unscanned":
        if seed:
            rows.append({"path": rel, "kind": "unscanned", "declaration": "", "category": "",
                         "extra": [], "missing": [], "note": "no named seat, environment or domain list extracted"})
        return "skipped"
    note = _seed_note(rel)
    for declaration, category, values in extracted:
        present = set(values)
        listed = _listed_for(category)
        extra = sorted(present - listed)
        missing = sorted(listed - present) if category in {"seats", "environments", "domains"} else []
        if extra or missing or note:
            rows.append({
                "path": rel,
                "kind": "difference",
                "declaration": declaration,
                "category": category,
                "extra": extra,
                "missing": missing,
                "note": note,
            })
    return "scanned"


def differences(root: Path | None = None) -> list[dict]:
    """Read named lists and report each difference. Never fails the build.

    Seed paths from the brief are always visited. Further declarations under
    core/, contracts/ and scripts/operations/ are discovered. Unfamiliar names
    in a declaration are extras. Unrelated literals in the same file are ignored.
    Unreadable files, including a malformed sibling beside a valid one, are named.
    Files with no extractable list are counted as skipped, not printed. Never
    prints setting values.
    """
    base = Path(root) if root is not None else REPO
    rows: list[dict] = []
    seen: set[str] = set()
    scanned = 0
    unreadable = 0
    skipped = 0

    def visit(rel: str, path: Path, seed: bool) -> None:
        nonlocal scanned, unreadable, skipped
        if rel in seen or rel in _SKIP_DISCOVER:
            return
        seen.add(rel)
        scanned += 1
        status = _append_file_rows(rows, rel, path, seed=seed)
        if status == "unreadable":
            unreadable += 1
        elif status == "skipped":
            skipped += 1

    for rel in DIFFERENCE_START:
        path = base / rel
        if not path.exists():
            rows.append({"path": rel, "kind": "missing_path", "declaration": "", "category": "",
                         "extra": [], "missing": [], "note": "path not in this tree"})
            continue
        if path.is_dir():
            children = _code_files(path)
            if not children:
                rows.append({"path": rel, "kind": "unscanned", "declaration": "", "category": "",
                             "extra": [], "missing": [], "note": "no named seat, environment or domain list extracted"})
                continue
            for child in children:
                visit(child.relative_to(base).as_posix(), child, True)
        else:
            visit(rel, path, True)

    for root_rel in DISCOVER_ROOTS:
        root_path = base / root_rel
        if not root_path.exists():
            continue
        for child in _code_files(root_path):
            visit(child.relative_to(base).as_posix(), child, False)

    rows.insert(0, {
        "path": "",
        "kind": "summary",
        "declaration": "",
        "category": "",
        "extra": [],
        "missing": [],
        "note": f"scanned {scanned} files; {unreadable} unreadable; {skipped} skipped with no named list",
    })
    return rows


def format_differences(rows: list[dict]) -> str:
    body = [r for r in rows if r.get("kind") != "summary"]
    summary = next((r for r in rows if r.get("kind") == "summary"), None)
    if not body and summary is None:
        return "no differences from the start paths\n"
    lines = ["name differences (read only; not faults when the list is short on purpose)"]
    if summary and summary.get("note"):
        lines.append(summary["note"])
    lines.append("")
    for row in body:
        kind = row.get("kind")
        decl = row.get("declaration") or ""
        category = row.get("category") or ""
        heading = row["path"]
        if decl:
            heading = f"{heading}  {decl}" + (f" ({category})" if category else "")
        lines.append(heading)
        if kind == "missing_path":
            lines.append("  missing: path not in this tree")
        elif kind == "unreadable":
            lines.append("  unreadable: could not read a declaration")
        elif kind == "unscanned":
            lines.append("  unscanned: no named seat, environment or domain list extracted")
        else:
            extra = ", ".join(row.get("extra") or []) or "-"
            missing = ", ".join(row.get("missing") or []) or "-"
            lines.append(f"  extra: {extra}")
            if row.get("category") == "seats":
                lines.append(f"  seats on the list not in this declaration: {missing}")
            elif row.get("category") == "environments":
                lines.append(f"  environments on the list not in this declaration: {missing}")
            elif row.get("category") == "domains":
                lines.append(f"  domains on the list not in this declaration: {missing}")
            elif row.get("missing"):
                lines.append(f"  on the list not in this declaration: {missing}")
        if row.get("note") and kind == "difference":
            lines.append(f"  note: {row['note']}")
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
