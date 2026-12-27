"""
Regression coverage for research_routes.py's import and Flask blueprint
registration. curator_server.py wraps the blueprint registration in a
try/except specifically so a failure there can't crash the whole server —
which means a broken import silently disables every /research/* route
without raising anywhere a normal test would notice. This test asserts the
blueprint actually registered, not just that curator_server.py imported
without an exception.
"""

import importlib.util
import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

from domains.curator import research_routes
from domains.curator.research_routes import research_bp, save_annotation, _get_recent_annotations


ROOT = Path(__file__).resolve().parents[1]


def test_research_routes_imports_annotations_module():
    assert callable(save_annotation)
    assert callable(_get_recent_annotations)


def test_research_blueprint_has_deferred_routes():
    # deferred_functions holds every @research_bp.route(...) registered at
    # import time; a nonzero count confirms the module's route decorators
    # ran. The real end-to-end check is registration on the live app, below.
    assert len(research_bp.deferred_functions) > 0


def test_research_blueprint_registers_on_curator_app(curator_client):
    app = curator_client.application
    research_routes = [
        str(rule) for rule in app.url_map.iter_rules()
        if str(rule).startswith("/api/research/") or str(rule).startswith("/research/")
    ]
    assert "/api/research/annotate" in research_routes, (
        "Research Intelligence blueprint did not register — curator_server.py "
        "silently swallows this failure at startup (see the try/except around "
        "`from research_routes import research_bp`), so this must be checked "
        "explicitly rather than relying on import-time exceptions."
    )


def test_generate_dive_uses_shared_secret_lookup(monkeypatch):
    script = (
        ROOT
        / "domains"
        / "curator"
        / "research"
        / "scripts"
        / "generate_dive.py"
    )
    spec = importlib.util.spec_from_file_location("test_generate_dive", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = {}

    monkeypatch.setattr(
        module,
        "get_secret",
        lambda *args: calls.setdefault("secret_args", args) and "test-key",
    )

    class FakeAnthropic:
        def __init__(self, *, api_key):
            calls["api_key"] = api_key

    monkeypatch.setitem(
        sys.modules, "anthropic", types.SimpleNamespace(Anthropic=FakeAnthropic)
    )

    module.get_anthropic_client()

    assert calls["secret_args"] == (
        "ANTHROPIC_API_KEY",
        "anthropic",
        "api_key",
    )
    assert calls["api_key"] == "test-key"


def _generate_dive_module(name):
    script = ROOT / "domains" / "curator" / "research" / "scripts" / "generate_dive.py"
    spec = importlib.util.spec_from_file_location(name, script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_dive_model_is_one_configured_value_with_its_true_cost_and_label(monkeypatch, tmp_path):
    module = _generate_dive_module("test_generate_dive_model")
    config = tmp_path / "config.json"
    monkeypatch.setattr(module, "PATHS", types.SimpleNamespace(config=config, repo=tmp_path))
    assert module.dive_model() == "claude-opus-5-6"                               # no config file: the default
    config.write_text('{"models": {"synthesis": {"model": "claude-sonnet-4-5"}}}')
    assert module.dive_model() == "claude-opus-5-6"                               # no dive entry: the default
    config.write_text('{"models": {"dive": {"model": "claude-sonnet-5-5"}}}')
    assert module.dive_model() == "claude-sonnet-5-5"
    config.write_text('{"models": {"dive": {"model": "claude-sonnet-4-5"}}}')     # retired 30 Nov 2026: its replacement
    assert module.dive_model() == "claude-sonnet-5-5"

    seen = {}

    class Messages:
        def create(self, **kwargs):
            seen.update(kwargs)
            return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="essay")],
                                         usage=types.SimpleNamespace(input_tokens=1000, output_tokens=1000))

    client = types.SimpleNamespace(messages=Messages())
    assert module.run_agent(client, "s", "u", "claude-opus-4-5", 0.3, "x")[1] == pytest.approx(0.030)
    assert "thinking" not in seen                                                 # Opus 4.5 refuses Sonnet 5.5's setting
    assert seen["max_tokens"] == 4000
    # Opus 5.6: $4 and $20 per million; room for its thinking, which is paid from max_tokens; none of the settings it refuses.
    assert module.run_agent(client, "s", "u", "claude-opus-5-6", 0.3, "x")[1] == pytest.approx(0.024)
    assert seen["model"] == "claude-opus-5-6" and seen["max_tokens"] == 16000
    assert not {"thinking", "temperature", "top_p", "top_k"} & set(seen)
    assert module.run_agent(client, "s", "u", "claude-sonnet-5-5", 0.3, "x")[1] == pytest.approx(0.012)
    assert seen["model"] == "claude-sonnet-5-5" and seen["thinking"] == {"type": "between_tools"}

    essay = module.assemble_essay({"topic": "t", "motivation": "m", "sessions": [], "domain": "d"}, "s", "c", 0.5,
                                  "claude-sonnet-5-5")
    assert "Synthesizer: claude-sonnet-5-5 · Challenger: claude-sonnet-5-5" in essay
    assert "temp 0." not in essay and "Est. cost: $0.50" in essay


def test_an_unpriced_dive_model_is_refused_before_any_call(monkeypatch, capsys):
    module = _generate_dive_module("test_generate_dive_unpriced")
    monkeypatch.setattr(module, "dive_model", lambda: "claude-unpriced")
    monkeypatch.setattr(module, "load_thread_data", lambda topic: {"sessions": [], "annotations": [], "motivation": ""})
    monkeypatch.setattr(module, "guard_has_findings", lambda data: None)
    monkeypatch.setattr(module, "build_synthesizer_user_prompt", lambda data: "")
    monkeypatch.setattr(module, "get_anthropic_client", lambda: pytest.fail("no call may be made"))
    monkeypatch.setattr(sys, "argv", ["generate_dive.py", "--topic", "t"])
    with pytest.raises(SystemExit):
        module.main()
    assert "no price known for model claude-unpriced" in capsys.readouterr().out


def test_dive_page_words_say_what_really_runs():
    research = ROOT / "domains" / "curator" / "research"
    assert "Grok" not in (research / "scan_render.py").read_text()
    assert "Grok challenge pass" in (research / "web" / "dive_confirm.html").read_text()
    config = json.loads((ROOT / "domains/guild/config/challenger_config.json").read_text())["challenger"]
    assert config["challenger_model"] == "grok-4.6" and config["primary_model"].startswith("claude-sonnet")


def test_scan_research_directions_use_scan_questions():
    dd = {
        "title": "Ukraine Security Guarantees",
        "metadata": {
            "interest": "Assess whether the guarantees are credible.",
            "focus": "Prioritize primary agreements and official statements.",
        },
        "analysis_html": """
            <h2>5. Next Questions</h2>
            <ul>
              <li>Which commitments are legally binding?</li>
              <li>What enforcement mechanisms exist?</li>
            </ul>
        """,
    }

    searches, targets = research_routes._scan_research_directions(dd)

    assert searches == [
        "Ukraine Security Guarantees",
        "Which commitments are legally binding?",
        "What enforcement mechanisms exist?",
    ]
    assert targets == [
        "Assess whether the guarantees are credible.",
        "Prioritize primary agreements and official statements.",
        "Which commitments are legally binding?",
        "What enforcement mechanisms exist?",
    ]
    assert all("Mackinder" not in item for item in searches + targets)


def test_scan_parser_keeps_focus_out_of_interest(tmp_path):
    scan = tmp_path / "abc12-test.md"
    scan.write_text("""# Test Scan

**Source:** Example
**URL:** https://example.com
**Date:** 2026-07-30
**Hash ID:** abc12

## Your Interest

Understand the core claim.

**Focus:** Prefer primary evidence.

---

## Scan Analysis

### 1. Why This Matters

This is a sufficiently detailed finding for the parser to retain.
""")

    parsed = research_routes._parse_scan_md(scan)

    assert parsed["metadata"]["interest"] == "Understand the core claim."
    assert parsed["metadata"]["focus"] == "Prefer primary evidence."


def test_inbox_add_creates_missing_feedback_directory(
    curator_client, tmp_path, monkeypatch
):
    research_root = tmp_path / "research-intelligence"
    monkeypatch.setattr(research_routes, "DATA_ROOT", research_root / "data")
    monkeypatch.setattr(research_routes, "STATE_ROOT", research_root)

    response = curator_client.post("/api/research/inbox/add", json={
        "title": "A source worth researching",
        "url": "https://example.com/source",
        "has_url": True,
        "scan_id": "abc12",
    })

    assert response.status_code == 200
    candidates = (
        research_root / "data" / "feedback" / "query_candidates.json"
    )
    assert candidates.exists()
    assert json.loads(candidates.read_text())[0]["scan_id"] == "abc12"


def test_dive_status_surfaces_logged_failure(curator_client, tmp_path, monkeypatch):
    from domains.curator.research.paths import ResearchPaths
    monkeypatch.setattr(research_routes,"PATHS",ResearchPaths(tmp_path/"repo",tmp_path,tmp_path/"state"))
    state_path = tmp_path / "dd_run_state.json"
    log_path = tmp_path / "failed-dive.log"
    output_path = tmp_path / "missing-dive.md"
    log_path.write_text("Error: Anthropic API key not found")
    state_path.write_text(json.dumps({
        "topic": "ukraine-security",
        "output_path": str(output_path),
        "log_path": str(log_path),
        "pid": 4242,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }))

    class FailedProcess:
        def poll(self):
            return 1

    monkeypatch.setattr(research_routes, "_DD_STATE_PATH", state_path)
    monkeypatch.setattr(research_routes, "_dd_proc", FailedProcess())

    response = curator_client.get("/api/research/generate-dive/status")

    assert response.status_code == 500
    assert response.get_json()["failed"] is True
    assert "Anthropic API key not found" in response.get_json()["error"]
    assert not state_path.exists()


def test_scan_page_waits_for_dive_and_opens_result(tmp_path, monkeypatch):
    (tmp_path / "abc12-synthetic.md").write_text("# Synthetic Scan\n")
    monkeypatch.setattr(research_routes, "SCANS_DIR", tmp_path)
    source, status, _ = research_routes.research_scan_view("abc12")
    assert status == 200

    assert "await fetch('/api/research/generate-dive/status')" in source
    assert "window.location.href = result.view_url" in source
    assert "Dive started — redirecting to Desk" not in source
