"""Interpret Scan documents and format follow-up research material.

Callers select and authorize document paths. These operations only read the
supplied file or transform supplied content; no route, job or store discovery.
"""
import re as _re
from pathlib import Path

from domains.curator.research.document_text import render_analysis_html as _dd_md_to_html


def parse_bibliography(md_path: Path) -> list:
    """
    Parse '## 7. Sources & Further Reading' (or similar) from a deep dive .md.
    Returns list of {raw, title, url, has_url, author, bracket_note}.
    """
    text = md_path.read_text()
    m = _re.search(
        r'##\s+\d*\.?\s*Sources[^\n]*\n(.*?)(?=\n## |\Z)',
        text, _re.DOTALL | _re.IGNORECASE
    )
    if not m:
        return []

    items = []
    for line in m.group(1).splitlines():
        line = line.strip().lstrip('- ').strip()
        if not line or line.startswith('---') or line.startswith('*Generated'):
            continue

        title_m   = _re.search(r'"([^"]+)"',   line)
        url_m     = _re.search(r'(https?://\S+)', line)
        bracket_m = _re.search(r'\[([^\]]+)\]', line)

        title        = title_m.group(1)   if title_m   else ''
        url          = url_m.group(1)     if url_m     else None
        bracket_note = bracket_m.group(1) if bracket_m else None

        author = ''
        if title_m:
            author = line[:title_m.start()].strip().rstrip('.,')

        items.append({
            'raw':          line,
            'title':        title,
            'url':          url,
            'has_url':      bool(url),
            'author':       author,
            'bracket_note': bracket_note,
        })

    return items


# How a Scan says in words what it read. Scans of 29 December 2026 have only this sentence and no fields.
READ_WORDS = {'article': "the article's own text", 'post': "the post's own text, from the briefing store"}
_OLD_READ = _re.compile(rf"^> Read for this scan: {READ_WORDS['article']} \(([\d,]+) characters\)", _re.MULTILINE)
_READ_FIELDS = (('read', 'Read'), ('characters', 'Read characters'), ('truncated', 'Read truncated'),
                ('from', 'Read from'), ('at', 'Read at'), ('sha256', 'Read sha256'), ('store', 'Resolved from'))


def read_fields(reading, store: str) -> str:
    """The lines a Scan's head carries about its reading (an article_reader.Reading). read_record reads them back."""
    values = {'read': reading.kind, 'characters': str(reading.characters),
              'truncated': 'yes' if reading.truncated else 'no', 'from': reading.url, 'at': reading.read_at,
              'sha256': reading.sha256, 'store': store}
    return ''.join(f'**{label}:** {values[key]}  \n' for key, label in _READ_FIELDS)


def read_record(text: str) -> dict | None:
    """What a saved Scan read, or None when it was written without a reading. None also for a head whose fields are
    incomplete: a claim of reading without its proof is not a record."""
    head = text.partition('\n## ')[0]         # below the head stands text typed by people
    found = {}
    for key, label in _READ_FIELDS:
        m = _re.search(rf'^\*\*{label}:\*\* (.+)$', head, _re.MULTILINE)
        if m:
            found[key] = m.group(1).strip()
    if found.get('read') in READ_WORDS and found.get('characters', '').isdigit() \
            and _re.fullmatch(r'[0-9a-f]{64}', found.get('sha256', '')):
        return {**found, 'characters': int(found['characters']), 'truncated': found.get('truncated') == 'yes'}
    old = _OLD_READ.search(text.partition('\n## Scan Analysis\n')[2])
    return {'read': 'article', 'characters': int(old.group(1).replace(',', ''))} if old else None


def scan_id(md_path: Path) -> str:
    return md_path.stem.split('-')[0]


def current_scans(scans_dir: Path, only: str = '') -> list[Path]:
    """One file for each article: the Scan that read it, the latest reading first, else the unread one it has.
    An unread Scan stays on disk beside the read one and is simply no longer the current one. `only` is one article ID."""
    best: dict = {}
    for path in sorted(scans_dir.glob(f'{only}-*.md' if only else '*.md')):
        record = read_record(path.read_text())
        rank = (record is not None, (record or {}).get('at', ''))
        if scan_id(path) not in best or rank > best[scan_id(path)][0]:
            best[scan_id(path)] = (rank, path)
    return [path for _, path in best.values()]


def parse_scan(md_path: Path) -> dict:
    """Parse a deep dive .md file into structured data for Flask rendering. `read` is present only when the Scan
    recorded a reading."""
    text  = md_path.read_text()
    lines = text.split('\n')

    title = lines[0].replace('# ', '').strip() if lines else 'Untitled'

    record = read_record(text)
    metadata: dict = {}
    for line in lines[1:20 + (len(_READ_FIELDS) if record else 0)]:
        for key, marker in [
            ('source',   '**Source:**'),
            ('url',      '**URL:**'),
            ('hash_id',  '**Hash ID:**'),
            ('published', '**Published:**'),
            ('interest', '**Your Interest:**'),
            ('focus',    '**Focus:**'),
            ('date',     '**Analyzed:**'),
            ('date',     '**Date:**'),
        ]:
            if line.startswith(marker):
                metadata[key] = line.replace(marker, '').strip()

    # Also extract ## Your Interest section (multi-line, common format)
    if 'interest' not in metadata or not metadata['interest']:
        interest_m = _re.search(
            r'##\s+Your Interest\s*\n(.*?)(?=\n\*\*Focus:\*\*|\n---|\n## |\Z)',
            text, _re.DOTALL | _re.IGNORECASE
        )
        if interest_m:
            metadata['interest'] = interest_m.group(1).strip()

    # Analysis: everything from first ## up to Sources section
    analysis_start = 0
    for i, line in enumerate(lines):
        if line.startswith('## '):
            analysis_start = i
            break
    analysis_raw = '\n'.join(lines[analysis_start:])
    # Strip ## Your Interest section — already shown in the meta card
    analysis_raw = _re.sub(
        r'^##\s+Your Interest\s*\n.*?(?=\n## )',
        '', analysis_raw, flags=_re.DOTALL | _re.IGNORECASE
    ).lstrip('\n -').strip()
    sources_m = _re.search(r'\n##\s+\d*\.?\s*Sources[^\n]*', analysis_raw, _re.IGNORECASE)
    if sources_m:
        analysis_raw = analysis_raw[:sources_m.start()]

    cost_m = _re.search(r'(\d+) input \+ (\d+) output tokens.*?\$(\d+\.\d+)', text)

    return {
        **({'read': record} if record else {}),
        'title':        title,
        'metadata':     metadata,
        'analysis_html': _dd_md_to_html(analysis_raw),
        'bibliography':  parse_bibliography(md_path),
        'cost':         cost_m.group(3) if cost_m else None,
        'tokens_in':    cost_m.group(1) if cost_m else None,
        'tokens_out':   cost_m.group(2) if cost_m else None,
    }


_SCAN_HEADING = 'What the Scan Established'


def _analysis_text(analysis_html: str) -> str:
    """The Scan's whole analysis as plain text. Its headings become '###', so that none of them opens a new
    section of the session file it is stored in."""
    from bs4 import BeautifulSoup as _BS
    blocks = []
    for el in _BS(analysis_html, 'html.parser').find_all(['h2', 'h3', 'p', 'li']):
        text = ' '.join(el.get_text().split())
        if not text or text == 'Scan Analysis':
            continue
        blocks.append({'h2': f'### {text}', 'h3': f'### {text}', 'li': f'- {text}'}.get(el.name, text))
    return '\n\n'.join(blocks)


def scan_material(session_text: str, header: dict) -> dict | None:
    """What a Scan gave to its synthetic session, or None for a real research session.

    `read` is 'article' or 'post' only when the Scan recorded a reading; anything else means it did not read. A session
    written before these fields existed returns empty strings for what it does not hold; callers must not guess them."""
    if header.get('scan_synthetic') != 'true':
        return None
    m = _re.search(rf'\n## {_SCAN_HEADING}\n(.*?)(?=\n---\n|\n## |\Z)', session_text, _re.DOTALL)
    made = _re.search(r'^\*Generated from scan ([0-9a-f]{5}) on ', session_text, _re.MULTILINE)
    return {
        'title':     header.get('article_title', ''),
        'source':    header.get('article_source', ''),
        'url':       header.get('article_url', ''),
        'published': header.get('article_published', ''),
        'scanned':   header.get('scanned_on', ''),
        'read':      header.get('scan_read', ''),
        'analysis':  m.group(1).strip() if m else '',
        'scan_id':   made.group(1) if made else '',
    }


def build_session(dd: dict, hash_id: str, topic: str) -> str:
    """Build a synthetic research session .md from a parsed scan for use by generate_dive.py.

    Nothing from the Scan is shortened or left out. `sources_reviewed` counts what the Scan read (its one
    article, or nothing when only the feed's summary was read); the reading list is counted apart, because
    nobody has opened it."""
    from datetime import date as _date
    today = _date.today().isoformat()
    metadata = dd.get('metadata') or {}
    analysis = _analysis_text(dd.get('analysis_html', ''))
    read = (dd.get('read') or {}).get('read', 'summary')

    # Extract findings from numbered scan analysis sections (### 1. Title + paragraph)
    # Section title + the whole of its first block, so that no finding is a fragment.
    analysis_html = dd.get('analysis_html', '')
    from bs4 import BeautifulSoup as _BS
    _soup = _BS(analysis_html, 'html.parser')
    findings = []
    for h in _soup.find_all(['h3', 'h2']):
        heading_text = h.get_text(strip=True)
        # Only numbered sections (e.g. "1. Why This Matters")
        if not _re.match(r'^\d+\.', heading_text):
            continue
        # Get the first non-empty paragraph or list item after the heading
        sibling = h.find_next_sibling()
        while sibling:
            text = sibling.get_text(' ', strip=True)
            if len(text) > 40:
                findings.append(f"{heading_text}: {' '.join(text.split())}")
                break
            sibling = sibling.find_next_sibling()
        if len(findings) >= 5:
            break
    # Fallback: strip HTML and grab long lines
    if not findings:
        plain = _re.sub(r'<[^>]+>', '\n', analysis_html)
        for line in _re.sub(r'\n{2,}', '\n', plain).strip().splitlines():
            line = line.strip()
            if len(line) > 60 and not _re.match(r'^\d+\.', line) and not line.startswith('#'):
                findings.append(line)
            if len(findings) >= 5:
                break
    findings_text = '\n'.join(f'- {f}' for f in findings) or '- (see scan analysis)'

    # Build sources in the [N] domain. "title".\n    url format that generate_dive.py parses
    bib = dd.get('bibliography', [])
    src_lines = []
    for i, item in enumerate(bib, 1):
        domain = item.get('domain', '') or ''
        if not domain and item.get('url'):
            domain = _re.sub(r'^https?://(www\.)?', '', item['url'] or '').split('/')[0]
        url_s   = item.get('url', '') or ''
        title_s = item.get('title') or item.get('raw', '').replace(url_s, '').strip()
        title_s = title_s.replace('"', "'") or url_s or '(untitled)'
        # generate_dive.py reads a source line only when something stands before the title: an empty domain
        # made it skip every item without a web address.
        domain  = domain or item.get('author') or 'No web address given'
        src_lines.append(f'[{i}] {domain}. "{title_s}".')
        if url_s:
            src_lines.append(f'    {url_s}')
    sources_text = '\n'.join(src_lines) if src_lines else '(none recorded)'

    return f"""# Session Findings: {topic}-001

<!-- MACHINE-READABLE HEADER — do not remove or reorder these lines -->
date: {today}
session: {topic}-001
topic: {topic}
cost: ${dd.get('cost') or '0.0000'}
duration: 1min
sources_reviewed: {1 if read in READ_WORDS else 0}
reading_suggested: {len(bib)}
scan_synthetic: true
article_title: {dd['title']}
article_source: {metadata.get('source', '')}
article_url: {metadata.get('url', '')}
article_published: {metadata.get('published', '')}
scanned_on: {metadata.get('date', '')}
scan_read: {read}
<!-- END HEADER -->

## Research Question

Analysis of scan {hash_id}: {dd['title']}

---

## Key Findings

{findings_text}

---

## {_SCAN_HEADING}

{analysis or '(the Scan held no analysis)'}

---

## Sources

{sources_text}

---

## Threads to Continue

- Deeper investigation of: {dd['title']}

---

*Generated from scan {hash_id} on {today}*
"""


def research_directions(dd: dict) -> tuple[list[str], list[str]]:
    """Derive topic-specific searches and triage targets from a Scan."""
    from bs4 import BeautifulSoup as _BS

    title = (dd.get('title') or 'Untitled scan').strip()
    motivation = (dd.get('metadata') or {}).get('interest', '').strip()
    focus = (dd.get('metadata') or {}).get('focus', '').strip()
    soup = _BS(dd.get('analysis_html', ''), 'html.parser')
    questions: list[str] = []

    for heading in soup.find_all(['h2', 'h3']):
        if 'next question' not in heading.get_text(' ', strip=True).lower():
            continue
        sibling = heading.find_next_sibling()
        while sibling and sibling.name not in ('h2', 'h3'):
            if sibling.name in ('ul', 'ol'):
                questions.extend(
                    item.get_text(' ', strip=True)
                    for item in sibling.find_all('li', recursive=False)
                    if item.get_text(' ', strip=True)
                )
            elif sibling.name == 'li':
                text = sibling.get_text(' ', strip=True)
                if text:
                    questions.append(text)
            sibling = sibling.find_next_sibling()

    # Preserve order while removing duplicates and blank entries.
    questions = list(dict.fromkeys(q.strip() for q in questions if q.strip()))
    if not questions:
        questions = [
            f"What primary evidence supports or challenges the claims in {title}?",
            f"What mechanisms explain the central outcome discussed in {title}?",
            f"What historical or empirical comparisons best test the argument in {title}?",
        ]

    searches = list(dict.fromkeys([title, *questions]))[:8]
    targets = list(dict.fromkeys(
        [item for item in (motivation, focus, *questions) if item]
    ))[:6]
    return searches, targets
