"""Offline recovery and fresh partner returns for START_1_5_RETURNS v0.3. Synthetic data only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
import json
import sqlite3

import pytest

from core.domain_operations.curator_returns import Finding, Source
from core.domain_operations.curator_search import LibraryInput, recall
from core.domain_operations.first_save import SaveRequest, curator_record
from test_first_save_14 import _conversation, _operation, _reload, ids


def _commit(path, req, interrupt=False):
    """Fixture only. Reopen the file on each attempt and commit before returning."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS saves (operation TEXT UNIQUE, payload TEXT)")
        row = db.execute("SELECT payload FROM saves WHERE operation=?", (req.operation_id,)).fetchone()
        item = curator_record(req, _reload(row[0]) if row else None, saved_at="2026-01-01")
        if not row:
            db.execute("INSERT INTO saves VALUES (?,?)", (req.operation_id, json.dumps(asdict(item))))
        if interrupt:
            raise InterruptedError
        return item.reference


@pytest.fixture
def library(tmp_path):
    origin = _conversation("mc")
    source = Source(origin.installation, origin.environment, ids.make("lib"), "article",
                    "https://example.test/comparison")
    first = SaveRequest(origin, source, _operation(), ids.make("trn"), "Training omitted?")
    second = replace(first, operation_id=_operation(), turn_id=ids.make("trn"),
                     origin=_conversation("cos"), reason="German writing style")
    path = tmp_path / "synthetic.db"
    with pytest.raises(InterruptedError):
        _commit(path, first, interrupt=True)
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT name FROM sqlite_master WHERE name='saves'").fetchall()
    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(lambda _: _commit(path, first), range(2))
    assert a == b == _commit(path, first)
    assert _commit(path, second) != a
    with pytest.raises(ValueError):
        _commit(path, replace(first, reason="Changed"))
    with closing(sqlite3.connect(path)) as db:
        items = tuple(_reload(row[0]) for row in db.execute("SELECT payload FROM saves ORDER BY rowid"))
    assert len(items) == 2
    note = dict(article_id="article", url=source.url, your_words="Separate setup costs.",
                timestamp="2025-12-31", by="owner")
    return LibraryInput(source, "Automation cost comparison", items, (note,), ())


@pytest.mark.parametrize("seat", ["cos", "mc"])
def test_fresh_return_without_id(library, seat):
    reader = _conversation(seat)
    before = recall(reader, " COST  comparison ", (library,), allowed=lambda *_: True)
    assert [i.origin.partner for i in before.occasions] == ["mc", "cos"]
    assert [s.reason for s in before.evidence.saves] == ["Training omitted?", "German writing style"]
    assert before.evidence.comments[0].text == "Separate setup costs."
    assert before.evidence.findings == ()
    old = Finding(library.source, "2026-02-01", "Training excluded.", False)
    new = Finding(library.source, "2026-02-02", "Training included in appendix.", True)
    result = recall(reader, "writing style", (replace(library, findings=(old, new)),), allowed=lambda *_: True)
    assert result.evidence.findings == (new,)
    assert result.occasions == library.items


def test_hidden_reason_and_withdrawal(library):
    reader = _conversation("mc")
    deny = lambda r, item: item != library.items[0].save
    assert recall(reader, "training", (library,), allowed=deny) is None
    assert recall(reader, "cost", (library,), allowed=deny).occasions == library.items[1:]
    assert recall(reader, "cost", (library,), allowed=lambda *_: False) is None
    assert recall(replace(reader, environment="dev"), "cost", (library,), allowed=lambda *_: True) is None
    def revoke(r, item):
        if item == library.source:
            revoke.calls += 1
        return revoke.calls < 3
    revoke.calls = 0
    assert recall(reader, "cost", (library,), allowed=revoke) is None


def test_only_visible_titles_can_be_ambiguous(library):
    other = replace(library, source=replace(library.source, source_id=ids.make("lib")), items=(), rows=())
    reader = _conversation("cos")
    with pytest.raises(ValueError, match="Which source"):
        recall(reader, "cost", (library, other), allowed=lambda *_: True)
    assert recall(reader, "cost", (library, other),
                  allowed=lambda r, item: item != other.source).occasions == library.items
