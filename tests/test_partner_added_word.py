"""A word a partner adds to a tutor's own list. INIT-2026-0036, the owner's case of 28 December: store "Praxis"."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from hashlib import sha256
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest

from core.domain_operations.return_context import WORD_FIELDS, intent_fingerprint
from core.domain_operations.tutor_words import WordListUnavailable, check_word, portuguese_word_list, source_name
from test_tutor_api import postgres  # noqa: F401
from test_tutor_sessions import tutor  # noqa: F401

CASE = ("Praxis", "practice, real use", "In der Praxis ist das anders.")


@pytest.fixture(params=["german", "portuguese"])
def words(request, tmp_path, monkeypatch):
    """One tutor's real list: add, remove, and the owner's visible rows as (word, english, status or hidden)."""
    if request.param == "german":
        import german_domain as domain
        path = tmp_path / "config/phrasebook.json"
        monkeypatch.setattr(domain, "_PHRASEBOOK_FILE", path)
        add, remove = domain.add_partner_word, domain.remove_partner_word

        def rows(owner=71):
            return [(r["german"], r["english"]) for r in domain.get_phrasebook_entries(user_id=owner)]

        def hide(word):
            entry, = [r for r in domain.get_phrasebook_entries(user_id=71) if r["german"] == word]
            assert domain.hide_phrase(entry["id"], user_id=71)
    else:
        connect = request.getfixturevalue("postgres")
        with closing(connect()) as db, db, db.cursor() as cur:
            cur.execute("DELETE FROM portuguese.vocabulary")
        made = portuguese_word_list(connect)
        add, remove = made.add, made.remove

        def rows(owner=71):
            with closing(connect()) as db, db, db.cursor() as cur:
                cur.execute("SELECT portuguese, english FROM portuguese.vocabulary WHERE user_id=%s AND status<>'oculto' "
                            "ORDER BY id", (owner,))
                return cur.fetchall()

        def hide(word):
            with closing(connect()) as db, db, db.cursor() as cur:
                cur.execute("UPDATE portuguese.vocabulary SET status='oculto' WHERE user_id=71 AND portuguese=%s", (word,))
    return SimpleNamespace(add=add, remove=remove, rows=rows, hide=hide, language=request.param)


def test_add_repeat_and_undo(words):
    one, two = str(uuid4()), str(uuid4())
    assert words.add(71, *CASE, "cos", one) == "added"
    assert words.add(71, *CASE, "cos", one) == "added" and len(words.rows()) == 1     # the same request again
    assert words.add(71, "PRAXIS", "something else", None, "mc", two) == "already_there"
    assert words.rows() == [CASE[:2]] and words.rows(72) == []
    words.remove(71, two)
    assert words.rows() == [CASE[:2]]
    words.remove(72, one)
    assert words.rows() == [CASE[:2]]
    words.remove(71, one)
    words.remove(71, one)
    assert words.rows() == []


def test_a_word_he_had_hidden_can_come_back(words):
    assert words.add(71, *CASE, "cos", str(uuid4())) == "added"
    words.hide("Praxis")
    assert words.add(71, "Praxis", "new meaning", None, "mc", str(uuid4())) == "added"
    assert words.rows() == [("Praxis", "new meaning")]


def test_words_added_at_the_same_moment_all_stay(words):
    with ThreadPoolExecutor(8) as pool:
        said = list(pool.map(lambda n: words.add(71, f"Wort {n % 12}", "word", None, "cos", str(uuid4())), range(24)))
    assert sorted(said) == ["added"] * 12 + ["already_there"] * 12
    assert sorted(words.rows()) == sorted((f"Wort {n}", "word") for n in range(12))


def test_a_damaged_or_unreachable_list_is_left_alone(tmp_path, monkeypatch):
    import german_domain as domain
    path = tmp_path / "config/phrasebook.json"
    path.parent.mkdir()
    path.write_text('{"phrases": [')
    monkeypatch.setattr(domain, "_PHRASEBOOK_FILE", path)
    with pytest.raises(WordListUnavailable):
        domain.add_partner_word(71, *CASE, "cos", str(uuid4()))
    assert path.read_text() == '{"phrases": ['

    def no_database():
        raise RuntimeError("offline")
    with pytest.raises(WordListUnavailable):
        portuguese_word_list(no_database).add(71, *CASE, "cos", str(uuid4()))


def test_the_page_and_a_partner_do_not_overwrite_each_other(tmp_path, monkeypatch):
    import german_domain as domain
    monkeypatch.setattr(domain, "_PHRASEBOOK_FILE", tmp_path / "config/phrasebook.json")

    def write(n):
        if n % 2:
            domain.save_lesen_phrase(f"Seite {n}", "page", "", "", user_id=71)
        else:
            domain.add_partner_word(71, f"Partner {n}", "partner", None, "mc", str(uuid4()))
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(write, range(40)))
    assert len(domain.get_phrasebook_entries(user_id=71)) == 40


class Listed:
    def __init__(self):
        self.kept = {}

    def add(self, owner, word, meaning, example, partner, operation):
        self.kept[operation] = word
        return "added"

    def remove(self, owner, operation):
        self.kept.pop(operation, None)


def _with_word(tutor):
    store, req, *_ = tutor
    listed = Listed()
    return replace(store, word_list=listed), listed, replace(
        req, review_requested=False, word="Praxis", word_meaning="practice")


def test_one_receipt_keeps_the_word_and_takes_it_back(tutor):  # noqa: F811
    store, listed, req = _with_word(tutor)
    saved = store.submit(req.origin, req)
    assert (saved.word, saved.word_outcome) == ("Praxis", "added") and list(listed.kept) == [req.operation_id]
    assert store.submit(req.origin, req, recover_only=True).word_outcome == "added"
    record, = store.receipts()[0]
    assert store.withdraw(record.exchange_id) and listed.kept == {}


def test_a_save_that_fails_leaves_no_word(tutor, monkeypatch):  # noqa: F811
    store, listed, req = _with_word(tutor)
    native = store._native

    def full(*args):
        raise OSError("disk full")
    with monkeypatch.context() as broken:
        broken.setattr(native, "append_locked", full)
        with pytest.raises(OSError):
            store.submit(req.origin, req)
    assert listed.kept == {} and store.receipts() == ([], [])


def test_no_list_means_no_save(tutor):  # noqa: F811
    store, _, req = _with_word(tutor)
    with pytest.raises(ValueError):
        replace(store, word_list=None).submit(req.origin, req)
    assert store.receipts() == ([], [])


def test_saves_made_before_words_existed_still_open(tutor):  # noqa: F811
    store, req, *_ = tutor
    req = replace(req, review_requested=False)
    old = {k: v for k, v in asdict(req).items() if k not in WORD_FIELDS}
    assert intent_fingerprint(req) == sha256(
        json.dumps(old, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    store.submit(req.origin, req)
    for path in (store.root / "sessions").glob("*.json") if store.language == "german" else store.root.glob("*.json"):
        text = json.loads(path.read_text())
        for row in [text] if store.language == "german" else text["sessions"]:
            del row["partner_record"]["word_outcome"]
            for field in WORD_FIELDS:
                del row["partner_record"]["request"][field]
        path.write_text(json.dumps(text))
    assert len(store.receipts()[0]) == 1 and store.submit(req.origin, req).replayed


@pytest.mark.parametrize("word, meaning, example", [
    (None, "meaning", None), ("Wort", None, None), ("Wort", "", None), ("Wort\nzwei", "word", None),
    ("W" * 101, "word", None), ("Wort", "m" * 201, None), ("Wort", "word", "e" * 301), (" Wort", "word", None)])
def test_the_word_and_its_meaning_are_short_single_lines(word, meaning, example):
    with pytest.raises(ValueError):
        check_word(word, meaning, example)


def test_the_portuguese_page_names_the_partner():
    assert source_name(f"partner:cos:{uuid4()}") == "Chief of Staff"
    assert source_name("leitura") == "leitura" and source_name(None) is None
    assert len(f"partner:cos:{uuid4()}") <= 50      # the column's size
