"""Find one article in Curator's own stores by its ID, for a Scan or a Deeper Dive.

Serves specs/curator-scan-reads-article-2026-12-30.md. What a browser says about an article is never used:
only the five-character ID comes in, and the title, address and text come from files this server wrote.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from domains.curator.data_paths import data_directory

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = data_directory(REPO_ROOT)
_ID = re.compile(r'[a-f0-9]{5}')


@dataclass(frozen=True)
class StoredArticle:
    """`text` is what the store holds (a feed summary, or an X post's own text). It is not a reading of an article."""
    hash_id: str
    title: str
    url: str
    source: str
    published: str
    category: str
    text: str
    store: str


class ArticleNotFound(LookupError):
    """The message is a plain sentence, fit to show to the owner."""


def _line(value) -> str:
    """One line. A line break in a feed's title could otherwise forge a field in the head of a saved Scan."""
    return ' '.join(str(value or '').split())


def _load(path):
    """The parsed file, or None: one missing or damaged store must not hide the next."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _in_list(name):
    def find(hash_id):
        rows = _load(DATA_DIR / name)
        rows = rows if isinstance(rows, list) else []
        return next((r for r in rows if isinstance(r, dict) and r.get('hash_id') == hash_id), None)
    return find


def _in_history(hash_id):
    history = _load(REPO_ROOT / 'curator_history.json')
    return history.get(hash_id) if isinstance(history, dict) else None


# Today's briefing first: it is on every host, while staging does not mount the cache or the history. The history
# comes last because it holds no text.
_STORES = (
    ('curator_latest', _in_list('curator_latest.json')),
    ('curator_radar', _in_list('curator_radar.json')),
    ('curator_cache', lambda hash_id: _load(REPO_ROOT / 'curator_cache' / f'{hash_id}.json')),
    ('curator_history', _in_history),
)


def belongs(hash_id: str, url: str) -> bool:
    """True when the ID was made from this address (feed_records.py: the first five characters of its MD5)."""
    return hashlib.md5(url.encode('utf-8')).hexdigest()[:5] == hash_id


def _article(hash_id, row, store) -> StoredArticle | None:
    url = _line(row.get('link') or row.get('url'))
    title = _line(row.get('title'))
    if not title or not url or not belongs(hash_id, url):
        return None
    return StoredArticle(hash_id=hash_id, title=title, url=url, source=_line(row.get('source')) or 'Unknown source',
                         published=_line(row.get('published')), category=_line(row.get('category')) or 'other',
                         text=str(row.get('summary') or ''), store=store)


def resolve(hash_id: str) -> StoredArticle:
    """The stored article with this ID. Raises ArticleNotFound for an unknown ID, and for a stored address that
    does not belong to the ID."""
    if not _ID.fullmatch(str(hash_id or '')):
        raise ArticleNotFound('That is not an article ID.')
    mismatch = False
    for store, find in _STORES:
        row = find(hash_id)
        if not isinstance(row, dict):
            continue
        article = _article(hash_id, row, store)
        if article:
            return article
        mismatch = True
    if mismatch:
        raise ArticleNotFound('The stored record of this article does not match its ID.')
    raise ArticleNotFound("This article is not in Curator's stored briefings.")


def from_saved_scan(hash_id: str, fields: dict) -> StoredArticle | None:
    """The article as an earlier Scan saved it, for a Deeper Dive after the stores have moved on. None when the saved
    address does not belong to the ID: Scans made before 30 December 2026 took their address from the browser."""
    return _article(hash_id, fields, 'saved scan')
