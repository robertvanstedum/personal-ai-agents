"""Host-injected Planning snapshot directory. No git, network, or live Studio."""
from pathlib import Path
import json

from core.shared_files.planning_sources import Row, Snapshot

_SOURCES = ('working', 'branch', 'published')


def _blank(value):
    return type(value) is not str or not value.strip()


def load_dir(root):
    """Read working.json, branch.json, and published.json from one sealed directory.

    A missing file is unavailable (None). An empty rows list is verified empty.
    Nothing is substituted from another source.
    """
    root = Path(root)
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise PermissionError
    sealed = root.resolve()
    views = {}
    for source in _SOURCES:
        path = (root / (source + '.json')).resolve()
        if path.parent != sealed:
            raise PermissionError
        if not path.is_file():
            views[source] = None
            continue
        try:
            data = json.loads(path.read_text())
        except (OSError, UnicodeError, json.JSONDecodeError):
            raise ValueError from None
        if type(data) is not dict or data.get('source') != source:
            raise ValueError
        version, checked, rows = data.get('version'), data.get('checked'), data.get('rows')
        if _blank(version) or type(rows) is not list:
            raise ValueError
        built = []
        for row in rows:
            if type(row) is not dict:
                raise ValueError
            item = Row(row.get('id'), row.get('topic'), row.get('revision'))
            if _blank(item.id) or _blank(item.topic) or _blank(item.revision):
                raise ValueError
            built.append(item)
        views[source] = Snapshot(source, version, checked, tuple(built))
    return views


def reader(root):
    views = load_dir(root)
    def snapshots(source):
        if source not in views:
            raise ValueError
        return views[source]
    return snapshots
