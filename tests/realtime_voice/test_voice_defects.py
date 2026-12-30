"""The voice defects of 30 Dec 2026 (specs/voice-defects-2026-12-30.md): the server's half of the requested and the served
model, and the browser's half (test_voice_defects.mjs) run with node. No provider, network or microphone."""
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from flask import Flask

from core.realtime_voice import bootstrap
from core.realtime_voice.providers import openai_realtime, xai_voice

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("script,done", [
    ("test_voice_defects.mjs", "32 voice-defect scenarios passed"),
    ("test_walk_rejoin.mjs", "walk rejoin:"),
])
def test_the_pages_half(script, done):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for shared controller functional checks")
    run = subprocess.run([node, str(ROOT / "tests/realtime_voice" / script)], capture_output=True, text=True, timeout=60, check=False)
    assert run.returncode == 0 and done in run.stdout, run.stdout + run.stderr


@pytest.mark.parametrize("provider,module,answer,served", [
    ("xai", xai_voice, {"value": "stand-in"}, "unknown"),
    ("xai", xai_voice, {"value": "stand-in", "model": "grok-voice-2026-11"}, "grok-voice-2026-11"),
    ("openai", openai_realtime, {"value": "stand-in"}, "unknown"),
])
def test_the_page_gets_a_real_model_to_connect_with_and_the_served_one_for_the_record(monkeypatch, capsys, provider, module, answer, served):
    reply = MagicMock()
    reply.json.return_value = answer
    monkeypatch.setattr(module.requests, "post", MagicMock(return_value=reply))
    monkeypatch.setattr(module, "get_secret", lambda *a, **k: "stand-in")
    monkeypatch.setattr(bootstrap, "_rate_limit_state", {})
    app = Flask(__name__)
    app.register_blueprint(bootstrap.create_bootstrap_blueprint(
        domain="test", locale="de-AT", is_production=lambda: False,
        get_persona=lambda name: {"name": "P", "prompt_txt": "p", "scenes": {}, "voices": {}}))
    got = app.test_client().post("/api/realtime-voice/bootstrap", json={"provider": provider, "persona": "p"},
                                 headers={"X-Minimoi-Auth-Id": "1"}).get_json()
    assert got["ok"] is True, got
    assert got["requested_model"] == module._DEFAULT_MODEL
    assert got["served_model"] == served and "model" not in got
    assert f"model={served} outcome=started" in capsys.readouterr().out
