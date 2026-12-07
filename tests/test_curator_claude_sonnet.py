"""Curator's Sonnet callers after claude-sonnet-4-5 was retired (30 Nov 2026)."""
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from domains.curator.research import claude_sonnet as S

ROOT = Path(__file__).resolve().parents[1]
THINKING = SimpleNamespace(type="thinking", thinking="")


def _client(content, calls):
    def create(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(content=content, stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=1000, output_tokens=100))
    return SimpleNamespace(messages=SimpleNamespace(create=create))


def _text(text):
    return [THINKING, SimpleNamespace(type="text", text=text)]


def _is_current(call):
    return call["model"] == "claude-sonnet-5-5" and call["thinking"] == {"type": "between_tools"}


def test_no_curator_code_names_a_retired_sonnet():
    """Only the module that maps the old name to the new one may hold it."""
    retired = re.compile(r"claude-sonnet-4-5|claude-sonnet-4-2025")
    found = [str(p.relative_to(ROOT)) for p in (ROOT / "domains/curator").rglob("*.py") if retired.search(p.read_text())]
    assert found == ["domains/curator/research/claude_sonnet.py"]


def test_a_saved_config_with_the_retired_name_gets_the_replacement():
    assert S.current_model("claude-sonnet-4-5") == S.current_model("claude-sonnet-4-5-20250929") == "claude-sonnet-5-5"
    assert S.current_model("claude-opus-4-5") == "claude-opus-4-5"
    assert S.request_options("claude-opus-4-5") == {}


def test_reply_text_skips_other_blocks_and_refuses_an_empty_answer():
    assert S.reply_text(SimpleNamespace(content=_text(" answer "))) == "answer"
    with pytest.raises(ValueError, match="refusal"):
        S.reply_text(SimpleNamespace(content=[THINKING], stop_reason="refusal"))


def test_feedback_tags(monkeypatch):
    from domains.curator import curator_feedback as F
    calls = []
    monkeypatch.setattr(F, "get_anthropic_api_key", lambda: "synthetic")
    monkeypatch.setattr(F, "Anthropic", lambda **kw: _client(_text('```json\n{"themes": ["gold"]}\n```'), calls))
    monkeypatch.setattr("domains.curator.feedback_prompts.metadata_prompt", lambda *a: "synthetic")
    assert F.extract_metadata({}, "good", "liked") == {"themes": ["gold"]}
    assert _is_current(calls[0])


def test_a_declined_scan_saves_nothing(monkeypatch, tmp_path):
    from domains.curator import curator_feedback as F
    monkeypatch.setattr(F, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(F, "get_anthropic_api_key", lambda: "synthetic")
    monkeypatch.setattr(F, "Anthropic", lambda **kw: _client([], []))
    article = {"title": "t", "source": "s", "url": "https://example.com/a"}
    assert F.generate_scan("abc12", article, "interest") == (None, None, None)
    assert not list(tmp_path.rglob("*.md"))


def test_weekly_connections(monkeypatch):
    from domains.curator import curator_intelligence as I
    calls = []
    monkeypatch.setattr(I, "_haiku_client", lambda: _client(_text("ideas"), calls))
    assert I._sonnet("p") == "ideas" and _is_current(calls[0])


def test_deep_dive_script(monkeypatch):
    from domains.curator import curator_deepdive as D
    calls = []
    monkeypatch.setattr(D, "get_anthropic_api_key", lambda: "synthetic")
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(Anthropic=lambda **kw: _client(_text("analysis"), calls)))
    assert D.analyze_with_sonnet("p") == "analysis" and _is_current(calls[0])


def test_research_observe():
    from domains.curator.research.agent import observe as O
    calls = []
    assert O.call_sonnet("s", "p", _client(_text("synthesis"), calls), S.SONNET_MODEL, 0.7) == ("synthesis", 1000, 100)
    assert _is_current(calls[0]) and O.compute_cost(1_000_000, 1_000_000) == 12


def test_teammate_read(monkeypatch):
    import anthropic
    from flask import Flask
    from domains.curator import research_routes as R
    from domains.curator.research.agent import leanings as L
    calls, stored = [], []
    monkeypatch.setattr(L, "get_leaning", lambda i: {"id": i, "topics": []})
    monkeypatch.setattr(L, "build_teammate_prompt", lambda leaning, summaries: ("s", "u"))
    monkeypatch.setattr(L, "store_teammate_read", lambda i, text: stored.append(text) or {"generated_at": "now"})
    monkeypatch.setattr(R, "get_secret", lambda *a: "synthetic")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: _client(_text("read"), calls))
    with Flask(__name__).test_request_context():
        body = R.api_teammate_read("x").get_json()
    assert body["ok"] and body["text"] == "read" and stored == ["read"] and _is_current(calls[0])
