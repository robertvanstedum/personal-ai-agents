"""Read an article's own text. The one reader behind Scan and Deeper Dive.

Serves specs/curator-scan-reads-article-2026-12-30.md. A headline, a feed summary or a subscription notice is not a
reading. Callers must not analyse an article whose Reading is not ok.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import ipaddress
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

import certifi
import requests
import urllib3
from bs4 import BeautifulSoup

from domains.curator.article_store import StoredArticle

MAX_CHARS = 12_000              # what one Scan or Dive is given of the article
MAX_BYTES = 5 * 1024 * 1024     # after decompression, so that a small compressed page cannot grow without limit
MAX_HOPS = 5
CONNECT_S, READ_S, TOTAL_S = 10, 15, 30
# Below this no page counts as the article. A judgement, not a measurement: it stands above a teaser of one to three
# paragraphs and below an ordinary short news report. Too high refuses a brief report; too low accepts a teaser.
MIN_CHARS = 600
MIN_SENTENCES = 3
# A page that says "subscribe to continue" shows an opening, sometimes a long one. Past this length the notice is taken
# for a banner beside a full text; an unusually long opening would pass.
GATED_CHARS = 3_000
# A short page made only of the feed's own summary tells nothing new. Feeds that carry whole articles run longer.
SUMMARY_CHARS, SUMMARY_NEW_CHARS = 2_500, 200
MIN_POST_CHARS = 20

_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)'
_X_HOSTS = {'x.com', 'twitter.com', 'mobile.twitter.com', 'mobile.x.com'}
_X_POST = re.compile(r'^/[^/]+/status/\d+')
_LINK = re.compile(r'https?://[^\s<>"\')\]]+')
_BLOCKS = ['p', 'li', 'blockquote', 'pre']
_LOOSE = _BLOCKS + ['div', 'section', 'td']

_SUBSCRIBE = 'only a subscription notice'
_CONSENT = 'only a cookie or consent notice'
# Words that stand at a closed door. They count at any length up to GATED_CHARS.
_GATE = ('subscribe to continue', 'subscribe to read', 'subscribe to unlock', 'to continue reading', 'to keep reading',
         'to read the full', 'subscribers only', 'this post is for paid subscribers', 'register to continue',
         'unlock this article', 'nur für abonnenten', 'jetzt weiterlesen', 'weiterlesen mit')
# Words also found on open pages. They only name the reason once a page has turned out to hold no article.
_NOTICES = (
    (_SUBSCRIBE, _GATE + ('already a subscriber', 'become a subscriber', 'subscribe now', 'free trial')),
    ('the page asks for a sign-in', ('log in to continue', 'sign in to continue', 'please log in', 'please sign in')),
    ('the page needs JavaScript', ('enable javascript', 'javascript is disabled', 'requires javascript',
                                   'turn on javascript')),
    ('the page asks for a check that a person is reading', ('verify you are human', 'checking your browser',
                                                            'are you a robot', 'unusual traffic')),
    (_CONSENT, ('accept cookies', 'accept all cookies', 'we use cookies', 'manage consent', 'privacy choices',
                'before you continue')),
)
# A consent page can run to several paragraphs of its own; a page that names cookies this often is about nothing else.
COOKIE_EVERY = 300
_ANY_NOTICE = tuple(word for _, words in _NOTICES for word in words)


@dataclass(frozen=True)
class Reading:
    """`ok` False means nothing was read and `reason` says why in plain words. `characters` counts `text`."""
    ok: bool
    reason: str = ''
    kind: str = ''              # 'article' (the page was fetched) or 'post' (an X post, from the briefing store)
    text: str = ''
    characters: int = 0
    truncated: bool = False
    url: str = ''               # the final address, after redirects
    read_at: str = ''           # UTC
    sha256: str = ''            # of `text`, exactly as the model received it


class _Refused(Exception):
    """Carries the plain reason out of any depth of the reader; read_article turns it into a Reading."""


class NotRead(Exception):
    """The article could not be read, so nothing is made from it. The message is the sentence shown to the owner."""

    def __init__(self, what: str, reason: str):
        super().__init__(f'{what} not made: the article could not be read ({reason}).')
        self.reason = reason


# ── The network, public addresses only ───────────────────────────────────────

def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split('%')[0])
    if ip.version == 6:
        # An IPv4 address inside an IPv6 one reaches the IPv4 host, so it is judged as that host.
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo or (None, None))[1]
        if inner is None and ip in ipaddress.ip_network('64:ff9b::/96'):
            inner = ipaddress.ip_address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            ip = inner
    return ip.is_global and not ip.is_multicast


def _checked(url: str) -> tuple[str, str]:
    """(normalised URL, one address to connect to). Refuses every host with any address that is not public."""
    if urlsplit(url).scheme.lower() not in ('http', 'https'):
        raise _Refused('address not allowed')
    try:
        url = requests.Request('GET', url).prepare().url        # quoting and international names, as requests does it
        parts = urlsplit(url)
        port = parts.port or (443 if parts.scheme == 'https' else 80)
    except (requests.RequestException, ValueError):
        raise _Refused('address not valid') from None
    if parts.username or parts.password or not parts.hostname:
        raise _Refused('address not allowed')
    try:
        found = [row[4][0] for row in socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)]
    except (OSError, UnicodeError):
        raise _Refused('the site was not found') from None
    if not found or not all(_public(address) for address in found):
        raise _Refused('address not allowed')
    return url, found[0]


def _open(url: str, address: str):
    """One GET without redirects, to the address that was checked. Connecting by name would look the name up a second
    time, and that second answer could be a private address."""
    parts = urlsplit(url)
    options = {'timeout': urllib3.Timeout(connect=CONNECT_S, read=READ_S)}
    if parts.scheme == 'https':
        pool = urllib3.HTTPSConnectionPool(address, parts.port or 443, server_hostname=parts.hostname,
                                           assert_hostname=parts.hostname, cert_reqs='CERT_REQUIRED',
                                           ca_certs=certifi.where(), **options)
    else:
        pool = urllib3.HTTPConnectionPool(address, parts.port or 80, **options)
    return pool.urlopen('GET', (parts.path or '/') + (f'?{parts.query}' if parts.query else ''), redirect=False,
                        retries=False, preload_content=False,
                        headers={'Host': parts.netloc, 'User-Agent': _AGENT, 'Accept-Encoding': 'gzip, deflate',
                                 'Accept': 'text/html,application/xhtml+xml,text/plain;q=0.8'})


def _body(response, deadline: float) -> tuple[bytes, bool]:
    """At most MAX_BYTES of the page, and whether there was more."""
    got = bytearray()
    for chunk in response.stream(65_536, decode_content=True):
        got += chunk
        if len(got) > MAX_BYTES:
            return bytes(got[:MAX_BYTES]), True
        if time.monotonic() > deadline:
            raise _Refused('timed out')
    return bytes(got), False


def _fetch(url: str) -> tuple[str, str, bytes, bool]:
    """(final URL, content type, page, cut off). Every hop is checked like the first address."""
    deadline = time.monotonic() + TOTAL_S
    for _ in range(MAX_HOPS + 1):
        url, address = _checked(url)
        if (urlsplit(url).hostname or '').removeprefix('www.') in _X_HOSTS:
            raise _Refused('the address leads to X, whose pages are not read')
        response = _open(url, address)
        try:
            if response.status in (301, 302, 303, 307, 308) and response.headers.get('Location'):
                url = urljoin(url, response.headers['Location'])
                continue
            if response.status != 200:
                raise _Refused(f'HTTP {response.status}')
            page, cut = _body(response, deadline)
            return url, response.headers.get('Content-Type') or '', page, cut
        finally:
            response.close()
    raise _Refused('too many redirects')


# ── The page's own text ──────────────────────────────────────────────────────

def _flat(text: str) -> str:
    return ' '.join(text.split())


def _has(text: str, words) -> bool:
    text = text.lower()
    return any(word in text for word in words)


def _paragraphs(container, tags) -> list[str]:
    """Running text only: no short scraps, no blocks that are mostly links, no short notices, nothing twice."""
    found = []
    for block in container.find_all(tags):
        if block.find(tags):
            continue                                    # its inner blocks are taken one by one
        text = _flat(block.get_text(' '))
        linked = sum(len(_flat(a.get_text(' '))) for a in block.find_all('a'))
        if len(text) <= 40 or linked * 2 > len(text) or (len(text) < 400 and _has(text, _ANY_NOTICE)):
            continue
        if text not in found:
            found.append(text)
    return found


def _extract(page: bytes, charset: str | None) -> tuple[str, str, bool]:
    """(the main text, all visible text, whether the page itself says it is not free to read)."""
    soup = BeautifulSoup(page, 'html.parser', from_encoding=charset)
    # schema.org's own mark for a closed article, which publishers set for search engines.
    closed = bool(re.search(rb'"isAccessibleForFree"\s*:\s*"?false', page, re.IGNORECASE))
    for tag in soup(['script', 'style', 'template', 'svg', 'nav', 'header', 'footer']):
        tag.decompose()
    seen = _flat(soup.get_text(' '))
    for tag in soup(['aside', 'form', 'noscript', 'button']):
        tag.decompose()
    places = soup.find_all(['article', 'main'])
    best = max((_paragraphs(place, _BLOCKS) for place in places), key=lambda p: sum(map(len, p)), default=[])
    for place, tags in ((soup, _BLOCKS), (soup, _LOOSE)):       # pages without <article>, then without <p>
        if sum(map(len, best)) >= MIN_CHARS:
            break
        other = _paragraphs(place, tags)
        best = max(best, other, key=lambda p: sum(map(len, p)))
    return '\n\n'.join(best), seen, closed


def _only_the_summary(text: str, stored: str) -> bool:
    """True when almost every run of five words on the page already stood in the feed's summary."""
    def words(value):
        return re.findall(r'\w+', value.lower())
    known = words(re.sub(r'<[^>]+>', ' ', stored))
    runs = {tuple(known[i:i + 5]) for i in range(len(known) - 4)}
    page = words(text)
    covered = set()
    for i in range(len(page) - 4):
        if tuple(page[i:i + 5]) in runs:
            covered.update(range(i, i + 5))
    return sum(len(w) + 1 for i, w in enumerate(page) if i not in covered) < SUMMARY_NEW_CHARS


def _why_not(text: str, seen: str, closed: bool, summary: str) -> str:
    """Why this page is not a reading of the article, or '' when it is."""
    size = len(text)
    if size < GATED_CHARS and (closed or _has(seen, _GATE)):
        return _SUBSCRIBE if size < MIN_CHARS else 'only the opening and a subscription notice'
    if size < MIN_CHARS:
        named = next((reason for reason, words in _NOTICES if _has(seen, words)), '')
        return named or f'too little text to be the article, {size} characters'
    if size < GATED_CHARS and text.lower().count('cookie') * COOKIE_EVERY >= size:
        return _CONSENT
    if len(re.findall(r'[.!?…。]["”’»)\]]*(?:\s|$)', text)) < MIN_SENTENCES:
        return 'no running text on the page'
    if summary and size < SUMMARY_CHARS and _only_the_summary(text, summary):
        return "only the feed's summary again"
    return ''


# ── Reading ──────────────────────────────────────────────────────────────────

def _read(kind: str, text: str, url: str, cut: bool) -> Reading:
    text, truncated = text[:MAX_CHARS], cut or len(text) > MAX_CHARS
    return Reading(ok=True, kind=kind, text=text, characters=len(text), truncated=truncated, url=url,
                   read_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                   sha256=hashlib.sha256(text.encode('utf-8')).hexdigest())


def _read_page(url: str, summary: str) -> Reading:
    final, content_type, page, cut = _fetch(url)
    media, _, rest = content_type.lower().partition(';')
    charset = re.search(r'charset=["\']?([\w-]+)', rest)
    charset = charset.group(1) if charset else None
    if media.strip() == 'text/plain':
        try:
            text = seen = page.decode(charset or 'utf-8', 'replace')
        except LookupError:
            text = seen = page.decode('utf-8', 'replace')
        closed = False
    elif media.strip() in ('', 'text/html', 'application/xhtml+xml'):
        text, seen, closed = _extract(page, charset)
    else:
        raise _Refused(f'not a web page but {media.strip()}')
    problem = _why_not(text, seen, closed, summary)
    if problem:
        raise _Refused(problem)
    return _read('article', text, final, cut)


def _read_post(article: StoredArticle) -> Reading:
    """An X post. Its stored text is the post itself, so it is a reading; when the post names an article, that article
    is what must be read. A t.co link is not followed: the bookmark pull resolved it, and stored the article's own
    address instead of the post's when there was one."""
    links = [link.rstrip('.,;:') for link in _LINK.findall(article.text)]
    named = [link for link in links
             if (urlsplit(link).hostname or '').removeprefix('www.') not in _X_HOSTS | {'t.co', 'pic.twitter.com'}]
    if named:
        return _read_page(named[0], '')
    text = _LINK.sub('', article.text).strip()
    if len(text) < MIN_POST_CHARS:
        raise _Refused("the post's own text is not in the briefing store")
    return _read('post', text, article.url, text.endswith('…'))      # X cuts a long post and marks the cut


def read_article(article: StoredArticle) -> Reading:
    """The article's own text now, or a Reading that is not ok and says why. Never raises. Does not try twice."""
    try:
        parts = urlsplit(article.url)
        if (parts.hostname or '').removeprefix('www.') in _X_HOSTS and _X_POST.match(parts.path):
            return _read_post(article)
        # An X bookmark's stored text was fetched from the article itself; it is not a summary to compare with.
        return _read_page(article.url, '' if article.source.startswith('X/') else article.text)
    except _Refused as refused:
        reason = str(refused)
    except urllib3.exceptions.TimeoutError:
        reason = 'timed out'
    except urllib3.exceptions.SSLError:
        reason = 'the secure connection failed'
    except (urllib3.exceptions.HTTPError, OSError):
        reason = 'could not connect'
    except Exception as exc:                                    # an odd page must end as a refusal, not a crash
        reason = f'the page could not be understood, {type(exc).__name__}'
    return Reading(ok=False, reason=reason)
