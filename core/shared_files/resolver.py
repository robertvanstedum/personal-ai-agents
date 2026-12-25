"""Local synthetic, single-writer prototype. No model input may supply a binding."""
from dataclasses import dataclass
from math import isfinite
from core.shared_files.broker import Context
from core.shared_files.dropbox_adapter import Gap
from core.shared_files.receipts import Receipts
from core.shared_files.simulation import SimulatedAppFolder


@dataclass(frozen=True)
class Hit:
    workspace: str
    reference: str  # opaque logical ID + revision, stable across adapter restarts
    relative_path: str
    checked_utc_epoch: float
    source: str = 'Synthetic Dropbox working copy'


class Resolver:
    """One pre-enrolled root. current() must independently authenticate the
    live private turn and return its exact Context or None on every check.
    No grant, polling, write, or historical fallback through this interface.
    """
    def __init__(self, adapter, binding, current):
        self._a, self._binding, self._current = adapter, binding, current
        self._guard()

    def _guard(self):
        a, c = self._a, self._binding
        fresh = self._current()
        if (type(fresh) is not Context or fresh.private is not True or type(c) is not Context or c.actor not in ('MC','CoS') or c.private is not True
                or c.purpose != 'discussion' or not c.chat or c.owner != a.broker.owner
                or not c.owner or type(a.transport) is not SimulatedAppFolder
                or type(a.receipts) is not Receipts or a.receipts.owner != c.owner
                or a.receipts.folder != a.folder or not a.receipts.separate_from(a.db)
                or fresh != c or not a.broker.allowed(c, a.folder.workspace)):
            raise PermissionError

    def _stamp(self):
        a = self._a
        cursor, checked = a.db.execute('SELECT cursor, refreshed FROM checkpoint').fetchone()
        if (a.alert or not cursor or checked is None or not isfinite(checked)
                or not 0 <= a.clock() - checked < 300):
            raise Gap
        return cursor, checked, a.transport.access_epoch(a.folder)

    def _resolve(self, query, ref):
        a, c = self._a, self._binding
        self._guard()
        stamp = self._stamp()
        refs = set(a.references(c))
        hits = []
        for _, _, meta in a._heads().values():
            if meta['deleted']:
                continue
            key, = a.db.execute('SELECT ref FROM versions WHERE fid=? AND rev=?',
                                (meta['file_id'], meta['rev'])).fetchone()
            if key not in refs or not meta['path'].startswith(a.folder.root + '/'):
                raise Gap
            relative = meta['path'][len(a.folder.root)+1:]
            if query.casefold() in relative.casefold():
                hits.append(Hit(a.folder.workspace, key, relative, stamp[1]))
        if ref is not None:
            if ref not in refs:
                raise PermissionError
            result = a.read(c, ref)
        else:
            result = tuple(hits)
        if stamp != self._stamp() or refs != set(a.references(c)):
            raise Gap
        self._guard()
        return result

    def find(self, query):
        if type(query) is not str or not query.strip():
            raise ValueError
        return self._resolve(query.strip(), None)

    def read(self, reference):
        if type(reference) is not str or not reference:
            raise ValueError
        return self._resolve('', reference)
