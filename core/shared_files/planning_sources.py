"""Synthetic read-only planning metadata.

select() reads only the snapshot argument. It returns the original rows,
including their recorded revisions, and does not claim those revisions are fresh.
None means unavailable. An empty rows tuple means that source was verified empty.
No source is substituted and nothing is loaded from anywhere else.
"""

from dataclasses import dataclass
from math import isfinite
from sys import float_info

_SOURCES = ('working', 'branch', 'published')


@dataclass(frozen=True)
class Row:
    id: str
    topic: str
    revision: str


@dataclass(frozen=True)
class Snapshot:
    source: str
    version: str
    checked: float
    rows: tuple


def _blank(value):
    return type(value) is not str or not value.strip()


def select(snapshot, query):
    """Match exact id or a case-insensitive topic substring. Sort by id."""
    if snapshot is None:
        raise LookupError('unavailable')
    if type(snapshot) is not Snapshot or _blank(query):
        raise ValueError
    if type(snapshot.source) is not str or snapshot.source not in _SOURCES or _blank(snapshot.version):
        raise ValueError
    checked = snapshot.checked
    if type(checked) not in (int, float) or not 0 <= checked <= float_info.max or not isfinite(checked):
        raise ValueError
    rows = snapshot.rows
    if type(rows) is not tuple:
        raise ValueError
    seen = set()
    for row in rows:
        if (
            type(row) is not Row
            or _blank(row.id)
            or _blank(row.topic)
            or _blank(row.revision)
            or row.id in seen
        ):
            raise ValueError
        seen.add(row.id)
    needle = query.casefold()
    return tuple(sorted(
        (row for row in rows if row.id == query or needle in row.topic.casefold()),
        key=lambda row: row.id,
    ))


def demo():
    """Fictional Harbor initiative. One snapshot per allowed source."""
    shared = 'harbor-01'
    count = 35
    branch_rows = tuple(
        Row(
            shared if index == 1 else f'harbor-{index:02d}',
            'Harbor initiative pier ledger' if index == 1 else f'Harbor initiative file {index:02d}',
            '4' if index == 1 else '1',
        )
        for index in range(1, count + 1)
    )
    # Same document as harbor-01 on the branch; revision 7 is the later draft.
    working_rows = (Row(shared, 'Harbor initiative pier ledger', '7'),)
    published_rows = (Row('kepler-recital', 'Unrelated recital program', '1'),)
    return {
        'branch': Snapshot('branch', 'harbor-branch-2', 2000.0, branch_rows),
        'working': Snapshot('working', 'harbor-working-5', 2500.0, working_rows),
        'published': Snapshot('published', 'recital-published-1', 1000.0, published_rows),
    }
