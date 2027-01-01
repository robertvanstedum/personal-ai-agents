"""A Scan reads the stored article before it analyses, or is not made (specs/curator-scan-reads-article-2026-12-30.md).
Fakes only: no network, no provider."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
from types import SimpleNamespace

from flask import Flask
import pytest
import urllib3

from domains.curator import article_reader as R, article_store, curator_feedback as F, research_routes as routes, scan_job
from domains.curator.research import scan_documents

ROOT = Path(__file__).resolve().parents[1]
URL = "https://example.com/harbor"
POST = "https://x.com/PortWatcher/status/1234567890"


def ident(url):
    return hashlib.md5(url.encode()).hexdigest()[:5]


ID = ident(URL)
SUMMARY = "Port chief calls the return of the dredger a long overdue step."
BODY = [f"On day {n} the dredger Marlin cleared {n * 40} cubic metres of silt from berth nine, the port office said."
        for n in range(1, 11)]


def page(*paragraphs, extra="", head="", tag="article"):
    inner = "".join(f"<p>{p}</p>" for p in paragraphs)
    return f"<html><head>{head}</head><body><nav><p>{'Menu words that nobody wrote as an article. ' * 9}</p></nav>" \
           f"<{tag}>{inner}</{tag}>{extra}<footer><p>{'All rights are reserved by the publisher. ' * 9}</p></footer></body></html>"


def stored(url=URL, text=SUMMARY, source="Example Wire", store="curator_latest"):
    return article_store.StoredArticle(ident(url), "Harbor dredging resumes", url, source, "2026-12-28", "other", text, store)


class Web:
    """A fake web: addresses by host name, answers by URL. Records what was asked for."""

    def __init__(self, monkeypatch):
        self.hosts, self.pages, self.opened, self.served = {}, {}, [], 0
        monkeypatch.setattr(R.socket, "getaddrinfo", self.lookup)
        monkeypatch.setattr(R, "_open", self.open)

    def lookup(self, host, port, **kw):
        found = self.hosts.get(host, "93.184.216.34")
        if found is None:
            raise socket.gaierror("no such host")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in found.split()]

    def open(self, url, address):
        self.opened.append((url, address))
        answer = self.pages.get(url, (404, "", {}))
        if isinstance(answer, Exception):
            raise answer
        status, body, headers = answer if isinstance(answer, tuple) else (200, answer, {})
        body = body.encode() if isinstance(body, str) else body

        def stream(size, decode_content):
            for i in range(0, len(body), size):
                self.served += len(body[i:i + size])
                yield body[i:i + size]
        return SimpleNamespace(status=status, headers={"Content-Type": "text/html; charset=utf-8", **headers},
                               stream=stream, close=lambda: None)


@pytest.fixture
def web(monkeypatch):
    return Web(monkeypatch)


# ── The reader ───────────────────────────────────────────────────────────────

def test_an_article_is_read_and_its_reading_recorded(web):
    web.pages[URL] = page(*BODY)
    got = R.read_article(stored())
    assert got.ok and got.kind == "article" and got.url == URL and not got.truncated
    assert got.text == "\n\n".join(BODY) and got.characters == len(got.text)       # no menu, no footer
    assert got.sha256 == hashlib.sha256(got.text.encode()).hexdigest() and got.read_at.endswith("Z")
    assert web.opened == [(URL, "93.184.216.34")]                                  # connected to the address checked


def test_a_redirect_is_followed_and_the_final_address_recorded(web):
    web.pages[URL] = (302, "", {"Location": "/2026/harbor"})
    web.pages["https://example.com/2026/harbor"] = page(*BODY)
    assert R.read_article(stored()).url == "https://example.com/2026/harbor"
    web.pages["https://example.com/2026/harbor"] = (302, "", {"Location": URL})
    assert R.read_article(stored()).reason == "too many redirects"
    assert len(web.opened) == 2 + R.MAX_HOPS + 1


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.5", "192.168.1.4", "169.254.169.254", "100.64.0.1", "0.0.0.0",
                                     "::1", "fe80::1%en0", "fd00::1", "::ffff:127.0.0.1", "64:ff9b::a9fe:a9fe",
                                     "93.184.216.34 10.0.0.5"])
def test_an_address_that_is_not_public_is_never_opened(web, address):
    web.hosts["example.com"] = address
    assert R.read_article(stored()).reason == "address not allowed" and web.opened == []


@pytest.mark.parametrize("url", ["file:///etc/hosts", "ftp://example.com/a", "javascript:alert(1)", "", "http://",
                                 "https://user:word@example.com/a"])
def test_only_plain_web_addresses_are_read(web, url):
    assert R.read_article(stored(url)).reason in ("address not allowed", "address not valid") and web.opened == []


def test_a_redirect_to_a_private_address_or_another_scheme_is_refused(web):
    web.hosts["inside.example"] = "169.254.169.254"
    for target in ("http://inside.example/latest/meta-data", "file:///etc/hosts"):
        web.opened.clear()
        web.pages[URL] = (301, "", {"Location": target})
        assert R.read_article(stored()).reason == "address not allowed" and len(web.opened) == 1


@pytest.mark.parametrize("answer, reason", [
    ((403, "", {}), "HTTP 403"),
    ((200, b"%PDF", {"Content-Type": "application/pdf"}), "not a web page but application/pdf"),
    (urllib3.exceptions.ReadTimeoutError(None, "u", "slow"), "timed out"),
    (urllib3.exceptions.SSLError("bad"), "the secure connection failed"),
    (ConnectionResetError(), "could not connect"),
    (ZeroDivisionError(), "the page could not be understood, ZeroDivisionError"),
])
def test_a_failure_is_a_plain_reason_and_never_an_exception(web, answer, reason):
    web.pages[URL] = answer
    got = R.read_article(stored())
    assert not got.ok and got.reason == reason and got.text == ""


def test_an_unknown_site_is_said(web):
    web.hosts["example.com"] = None
    assert R.read_article(stored()).reason == "the site was not found"


@pytest.mark.parametrize("html, reason", [
    (page(*BODY[:4], extra="<div>Subscribe to continue reading</div>"), "only a subscription notice"),
    (page(*BODY[:8], extra="<div>To continue reading, choose a plan.</div>"), "only the opening and a subscription notice"),
    (page(*BODY[:8], head='<script type="application/ld+json">{"isAccessibleForFree": false}</script>'),
     "only the opening and a subscription notice"),
    (page("We use cookies and similar tools to run this site. Choose which ones you accept below. " * 12),
     "only a cookie or consent notice"),
    ('<html><body><div id="root"></div><noscript>You need to enable JavaScript to run this app.</noscript></body></html>',
     "the page needs JavaScript"),
    (page("Please log in with your account to see this page."), "the page asks for a sign-in"),
    (page("Checking your browser before you can go on to the site."), "the page asks for a check that a person is reading"),
])
def test_a_notice_is_not_an_article(web, html, reason):
    web.pages[URL] = html
    got = R.read_article(stored())
    assert not got.ok and got.reason == reason


def test_a_short_page_is_refused_at_the_limit_and_a_short_report_just_over_it_is_read(web):
    line = "The dredger Marlin returned to berth nine today. "            # 49 characters
    web.pages[URL] = page(line * 12)                                       # 587 once trimmed
    assert R.read_article(stored()).reason == "too little text to be the article, 587 characters"
    web.pages[URL] = page(line * 13)
    assert R.read_article(stored()).ok


def test_a_list_of_links_and_headlines_is_not_running_text(web):
    links = "".join(f'<li><a href="/{n}">{BODY[0]}</a></li>' for n in range(20))
    web.pages[URL] = f"<html><body><main><ul>{links}</ul></main></body></html>"
    assert not R.read_article(stored()).ok
    web.pages[URL] = page(*[f"Headline number {n} about the harbor and its many ships" for n in range(20)])
    assert R.read_article(stored()).reason == "no running text on the page"


def test_the_feeds_summary_again_is_not_a_reading_but_a_whole_article_in_the_feed_is(web):
    web.pages[URL] = page(*BODY[:8])
    assert R.read_article(stored(text="<p>" + " ".join(BODY[:8]) + "</p>")).reason == "only the feed's summary again"
    assert R.read_article(stored(text=BODY[0])).ok
    long = [f"{p} The harbor master added note {n} on the depth of the channel." for n, p in enumerate(BODY * 3)]
    web.pages[URL] = page(*long)
    assert R.read_article(stored(text=" ".join(long))).ok                  # some feeds carry the full text


def test_words_about_subscribing_do_not_refuse_a_long_article(web):
    long = [f"{p} The harbor master added note {n} on the depth of the channel." for n, p in enumerate(BODY * 3)]
    web.pages[URL] = page(*long, extra="<div>Subscribe to continue reading our other work. We use cookies.</div>")
    assert R.read_article(stored()).ok


def test_a_page_without_paragraph_tags_is_read(web):
    web.pages[URL] = "<html><body>" + "".join(f"<div>{p}</div>" for p in BODY) + "</body></html>"
    assert R.read_article(stored()).text == "\n\n".join(BODY)


def test_an_oversized_page_is_read_only_up_to_the_limit(web, monkeypatch):
    monkeypatch.setattr(R, "MAX_BYTES", 100_000)
    web.pages[URL] = page(*(f"{n}: {p}" for n in range(3_000) for p in BODY))
    got = R.read_article(stored())
    assert got.ok and got.truncated and got.characters == R.MAX_CHARS
    assert web.served <= 100_000 + 65_536


def test_a_page_that_drips_is_given_up(web, monkeypatch):
    monkeypatch.setattr(R, "TOTAL_S", -1)
    web.pages[URL] = page(*BODY)
    assert R.read_article(stored()).reason == "timed out"


def test_an_x_post_is_read_from_the_store_and_x_is_never_opened(web):
    text = "The dredger is back at berth nine. Watch the tonnage figures in March. https://t.co/abc"
    got = R.read_article(stored(POST, text, "X/@PortWatcher"))
    assert got.ok and got.kind == "post" and got.text == text.removesuffix(" https://t.co/abc") and got.url == POST
    assert not got.truncated and R.read_article(stored(POST, "A long post that X itself cut off here…")).truncated
    assert R.read_article(stored(POST, "")).reason == "the post's own text is not in the briefing store"
    assert web.opened == []


def test_the_article_an_x_post_names_is_what_is_read(web):
    web.pages[URL] = page(*BODY)
    post = stored(POST, f"Worth your time: {URL}.", "X/@PortWatcher")
    assert (R.read_article(post).kind, R.read_article(post).url) == ("article", URL)
    web.pages[URL] = (403, "", {})
    assert R.read_article(post).reason == "HTTP 403"                       # the post does not stand in for the article


def test_a_link_that_leads_to_x_is_not_read(web):
    web.pages[URL] = (301, "", {"Location": "https://x.com/i/article/1"})
    assert "leads to X" in R.read_article(stored()).reason and len(web.opened) == 1


def test_a_connection_goes_to_the_checked_address_under_the_sites_name(monkeypatch):
    made = {}

    class Pool:
        def __init__(self, host, port, **options):
            made.update(host=host, port=port, **options)

        def urlopen(self, method, target, **options):
            made.update(target=target, **options)
    monkeypatch.setattr(R.urllib3, "HTTPSConnectionPool", Pool)
    R._open("https://example.com/a?b=1", "93.184.216.34")
    assert (made["host"], made["server_hostname"], made["assert_hostname"]) == ("93.184.216.34", "example.com", "example.com")
    assert made["target"] == "/a?b=1" and made["headers"]["Host"] == "example.com" and made["redirect"] is False


# ── The store ────────────────────────────────────────────────────────────────

@pytest.fixture
def stores(tmp_path, monkeypatch):
    monkeypatch.setattr(article_store, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(article_store, "REPO_ROOT", tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "curator_cache").mkdir()

    def write(store, url=URL, hash_id=None, title="Harbor dredging resumes"):
        hash_id = hash_id or ident(url)
        row = {"hash_id": hash_id, "title": title, "source": "Example Wire", "published": "2026-12-28", "summary": store}
        if store == "curator_cache":
            (tmp_path / f"curator_cache/{hash_id}.json").write_text(json.dumps({**row, "url": url}))
        elif store == "curator_history":
            (tmp_path / "curator_history.json").write_text(json.dumps({hash_id: {**row, "url": url, "summary": None}}))
        else:
            (tmp_path / f"data/{store}.json").write_text(json.dumps([{"hash_id": "zzzzz"}, {**row, "link": url}]))
    return write


def test_the_stores_are_asked_in_order_and_a_damaged_one_does_not_hide_the_next(stores, tmp_path):
    for store in ("curator_history", "curator_cache", "curator_radar", "curator_latest"):
        stores(store)
        article = article_store.resolve(ID)
        assert (article.store, article.url, article.text) == (store, URL, "" if store == "curator_history" else store)
    (tmp_path / "data/curator_latest.json").write_text("{broken")
    assert article_store.resolve(ID).store == "curator_radar"


def test_an_unknown_id_and_an_address_that_does_not_fit_the_id_are_refused(stores):
    for bad in (ID, "../ab", "", None):
        with pytest.raises(article_store.ArticleNotFound):
            article_store.resolve(bad)
    stores("curator_latest", url="https://elsewhere.test/x", hash_id=ID)
    with pytest.raises(article_store.ArticleNotFound, match="does not match"):
        article_store.resolve(ID)
    stores("curator_cache")
    assert article_store.resolve(ID).store == "curator_cache"


# ── The Scan, from the button to the page ────────────────────────────────────

@pytest.fixture
def world(tmp_path, monkeypatch, web, stores):
    """The real route, job and status in one process. `asked` holds every prompt a model would have been paid for."""
    data, scans, asked = tmp_path / "research", tmp_path / "interests/2026/scans", []
    data.mkdir()
    for module in (F, scan_job):
        monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(F, "_RESEARCH_DATA", data)
    monkeypatch.setattr(F, "get_anthropic_api_key", lambda: "synthetic")

    def create(**kwargs):
        asked.append(kwargs["messages"][0]["content"])
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="## 1. Finding\n\nDone.")],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=20))
    monkeypatch.setattr(F, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=create)))
    monkeypatch.setattr(routes, "PATHS", SimpleNamespace(persisted=Path))
    monkeypatch.setattr(routes, "DATA_ROOT", data)
    monkeypatch.setattr(routes, "SCANS_DIR", scans)
    monkeypatch.setattr(routes, "_SCAN_STATE_PATH", data / "scan_run_state.json")
    monkeypatch.setattr(routes, "_scan_proc", None)

    def job(argv, stdout=None, **kw):
        """Runs the job here; its output goes to the log the route opened, as the real one's does."""
        monkeypatch.setattr(sys, "argv", argv[1:])
        with contextlib.redirect_stdout(io.StringIO()) as said:
            code = scan_job.main()
        stdout.write(said.getvalue().encode())
        return SimpleNamespace(pid=1, poll=lambda: code)
    monkeypatch.setattr(routes.subprocess, "Popen", job)
    app = Flask("scan")
    app.register_blueprint(routes.research_bp)
    client = app.test_client()

    def press(hash_id=ID, **body):
        started = client.post("/api/research/generate-scan", json={"hash_id": hash_id, "interest": "Why now?", **body})
        return started, client.get(f"/api/research/generate-scan/status?hash_id={hash_id}")
    return SimpleNamespace(press=press, client=client, asked=asked, scans=scans, web=web, stores=stores, data=data)


def test_a_read_article_becomes_a_scan_with_its_record(world):
    world.stores("curator_latest")
    world.web.pages[URL] = page(*BODY)
    started, status = world.press(focus="Tonnage")
    assert started.json["running"] and status.json["view_url"] == f"/research/scan/{ID}"
    prompt, = world.asked
    assert BODY[7] in prompt and "Tonnage" in prompt and SUMMARY not in prompt and "curator_latest" not in prompt
    assert "Not stated in the text." in prompt and "Do not fill a gap from memory" in prompt
    saved, = world.scans.glob(f"{ID}-*.md")
    text = saved.read_text()
    body = "\n\n".join(BODY)
    for line in ("**Read:** article", f"**Read characters:** {len(body)}", "**Read truncated:** no", f"**Read from:** {URL}",
                 f"**Read sha256:** {hashlib.sha256(body.encode()).hexdigest()}", "**Resolved from:** curator_latest"):
        assert f"\n{line}  \n" in text
    record = scan_documents.parse_scan(saved)["read"]
    assert record["characters"] == len(body) and record["truncated"] is False and record["at"].endswith("Z")
    assert scan_documents.parse_scan(saved)["metadata"]["published"] == "2026-12-28"
    assert "scan_read: article" in scan_documents.build_session(scan_documents.parse_scan(saved), ID, "t")
    shown = world.client.get(f"/research/scan/{ID}").get_data(as_text=True)
    assert f"own text ({len(body):,} characters)" in shown.replace("&#x27;", "'")
    world.press()
    assert len(world.asked) == 1                                           # a Scan that read is not made twice


def test_what_the_browser_says_about_the_article_is_not_read(world):
    world.stores("curator_latest")
    world.web.pages[URL] = page(*BODY)
    forged = {"title": "FORGED", "url": "http://169.254.169.254/", "summary": "FORGED", "source": "FORGED"}
    assert world.press(article=forged, **forged)[1].json["ok"]
    assert "FORGED" not in world.asked[0] and [u for u, _ in world.web.opened] == [URL]
    assert "FORGED" not in next(world.scans.glob("*.md")).read_text()
    assert json.loads((world.data / f"scan_jobs/{ID}.json").read_text()) == {"hash_id": ID, "interest": "Why now?", "focus": ""}


def test_an_unknown_article_is_404_and_starts_nothing(world):
    started, _ = world.press(article={"title": "T", "url": URL})
    assert started.status_code == 404 and "not in Curator's stored briefings" in started.json["error"]
    assert not (world.data / "scan_jobs").exists() and world.web.opened == []


def test_an_unread_article_costs_nothing_saves_nothing_and_can_be_tried_again(world):
    world.stores("curator_latest")
    world.web.pages[URL] = (403, "", {})
    _, status = world.press()
    assert status.status_code == 200 and status.json["refused"] and not status.json["running"]
    assert status.json["error"] == "Scan not made: the article could not be read (HTTP 403)."
    assert world.asked == [] and not world.scans.exists()
    world.web.pages[URL] = page(*BODY)
    assert world.press()[1].json["view_url"] and len(world.asked) == 1


def test_an_old_unread_scan_stays_and_does_not_stand_in_the_way(world):
    world.stores("curator_latest")
    world.scans.mkdir(parents=True)
    old = world.scans / f"{ID}-harbor-dredging-resumes.md"
    old.write_text("# Harbor dredging resumes\n\n**Source:** Example Wire\n**Date:** 2026-12-01\n\n## Scan Analysis\n\n"
                   "> Read for this scan: the feed's summary only. The article's page could not be read (HTTP 403).\n\nA guess.\n")
    before = old.read_bytes()
    assert "A guess." in world.client.get(f"/research/scan/{ID}").get_data(as_text=True)
    world.web.pages[URL] = page(*BODY)
    assert world.press()[1].json["ok"] and len(world.asked) == 1
    assert old.read_bytes() == before
    assert {p.name for p in world.scans.glob("*.md")} == {old.name, f"{ID}-harbor-dredging-resumes-read.md"}
    assert "A guess." not in world.client.get(f"/research/scan/{ID}").get_data(as_text=True)
    assert [s["filename"] for s in world.client.get("/api/research/scans").json["scans"]] == [f"{ID}-harbor-dredging-resumes-read.md"]
    index = (world.scans / "index.html").read_text()
    assert index.count(f"/research/scan/{ID}") == 1


def test_a_scan_of_29_december_that_read_the_article_still_counts(tmp_path):
    analysis = "\n## Scan Analysis\n\n> Read for this scan: the article's own text (4,200 characters).\n"
    assert scan_documents.read_record("# T\n" + analysis) == {"read": "article", "characters": 4200}
    assert scan_documents.read_record("# T\n\n## Your Interest\n\nRead for this scan: the article's own text (1 characters)\n") is None
    # A claim without its proof, and a claim typed by a person below the head, are not records.
    assert scan_documents.read_record("# T\n**Read:** article\n") is None
    assert scan_documents.read_record("# T\n\n## Your Interest\n\n**Read:** article\n**Read characters:** 9\n"
                                      f"**Read sha256:** {'a' * 64}\n") is None


def test_the_library_says_which_scans_read_their_article(world, tmp_path, monkeypatch):
    from domains.curator import curator_server
    world.stores("curator_latest")
    world.web.pages[URL] = page(*BODY)
    world.press()
    (world.scans / "abc12-old.md").write_text("# Old\n")
    (tmp_path / "curator_history.json").write_text(json.dumps({
        i: {"url": f"https://example.com/{i}", "title": i, "bookmarked": True} for i in (ID, "abc12", "def34")}))
    monkeypatch.setattr(curator_server, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(curator_server, "_DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(curator_server, "HISTORY_PATH", tmp_path / "curator_history.json")
    rows = curator_server.app.test_client().get("/api/library").json["articles"]
    assert {r["hash_id"]: (r["deep_dive_url"], r["scan_read"]) for r in rows} == {
        ID: (f"/research/scan/{ID}", True), "abc12": ("/research/scan/abc12", False), "def34": (None, False)}


# ── One path only ────────────────────────────────────────────────────────────

def test_the_older_ways_to_a_scan_are_gone():
    from domains.curator import curator_server
    import minimoi_portal.app as portal
    assert curator_server.app.test_client().get("/deepdive?hash_id=abc12&interest=x").status_code == 404
    rules = {rule.rule for rule in portal.app.url_map.iter_rules()}
    assert "/deepdive" not in rules and "/guest/deep-dive" not in rules
    listed = subprocess.run(["git", "grep", "-lE", r"_article_text|resolve_article_reference|trigger_deepdive|/deepdive",
                             "--", "domains", "minimoi_portal", "scripts", "config", "core"],
                            cwd=ROOT, capture_output=True, text=True).stdout
    assert listed == ""
    result = subprocess.run([sys.executable, str(ROOT / "domains/curator/curator_feedback.py"), "bookmark"],
                            capture_output=True, text=True)
    assert result.returncode == 1 and "requires article rank" in result.stdout
