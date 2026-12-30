"""A scan reads the article's own text, and says so plainly when it could not (29 December 2026: a scan was
given one sentence of feed summary and analysed the headline)."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from domains.curator import curator_feedback as F

ARTICLE = {"title": "Harbor dredging resumes", "source": "Example Wire", "url": "https://example.com/harbor",
           "summary": "Port chief calls it a &#039;long overdue&#039; step."}


@pytest.fixture
def scan(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(F, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(F, "_RESEARCH_DATA", tmp_path / "research-data")
    monkeypatch.setattr(F, "get_anthropic_api_key", lambda: "synthetic-key")

    def create(**kwargs):
        calls.append(kwargs["messages"][0]["content"])
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="## Findings\n\nDone.")],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=20))
    monkeypatch.setattr(F, "Anthropic", lambda **kw: SimpleNamespace(messages=SimpleNamespace(create=create)))

    def run(fetched):
        monkeypatch.setattr(F, "_article_text", lambda url: fetched)
        markdown, _, path = F.generate_scan("abc12", ARTICLE, "Why now?")
        return calls[-1], markdown, Path(path).with_suffix(".html").read_text()
    return run


def test_the_model_is_given_the_article_and_the_page_says_what_was_read(scan):
    body = "The dredger Marlin returned to berth nine on Tuesday. " * 40
    prompt, markdown, html = scan((body, None))
    assert "dredger Marlin" in prompt and "Base the analysis on the article text" in prompt
    assert "'long overdue'" in prompt and "&#039;" not in prompt          # the feed's summary, decoded
    said = f"the article's own text ({len(body):,} characters)"
    assert said in markdown and "own text" in html


def test_a_page_that_cannot_be_read_is_said_not_guessed(scan):
    prompt, markdown, _ = scan(("", "HTTP 403"))
    assert "NOT AVAILABLE" in prompt and "only the feed's summary was read" in prompt
    assert "could not be read (HTTP 403)" in markdown


def test_fetching_never_fails_a_scan(monkeypatch):
    import curator_utils
    monkeypatch.setattr(curator_utils, "fetch_destination_text",
                        lambda url, tweet, **kw: {"text": "", "source": "tweet_fallback", "error": "Timeout after 15s"})
    assert F._article_text("https://example.com/x") == ("", "Timeout after 15s")
    assert F._article_text("file:///etc/hosts")[0] == "" and F._article_text(None)[0] == ""
    monkeypatch.setattr(curator_utils, "fetch_destination_text", lambda *a, **kw: 1 / 0)
    assert F._article_text("https://example.com/x") == ("", "ZeroDivisionError")
    monkeypatch.setattr(curator_utils, "fetch_destination_text",
                        lambda url, tweet, **kw: {"text": "x" * kw["max_chars"], "source": "fetched", "error": None})
    assert len(F._article_text("https://example.com/x")[0]) == F.SCAN_ARTICLE_CHARS
