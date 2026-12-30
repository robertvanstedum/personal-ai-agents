"""Both language archives show a session's corrections and next focus, whichever way the review was stored.

Pillar 3 finding F6 (30 December 2026): the archive pages read only ``corrections``. Reviews written by the review
router store the same pairs under ``errors`` and add ``next_focus``, so those sessions showed a summary and strengths
and nothing a learner could act on. Earlier sessions are read as they are; nothing stored is rewritten.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PAIR = {"original": "eu fui no mercado", "correction": "eu fui ao mercado", "explanation": "ir a, not ir em"}


def _session(reviewer_output, sid=1):
    return {"id": sid, "created_at": "2026-12-30T10:00:00", "source": "ki_sessao", "persona": "Ana", "scene": "",
            "duration_estimate_min": 5, "raw_transcript": "", "reviewer_output": reviewer_output}


def _arquivo(portuguese_client, monkeypatch, reviewer_output):
    from domains.portuguese import html_server
    monkeypatch.setattr(html_server, "_pt_get_conversas_sessions", lambda user_id, limit=10: [_session(reviewer_output)])
    monkeypatch.setattr(html_server, "_pt_get_writing_sessions", lambda user_id, limit=10: [])
    monkeypatch.setattr(html_server, "_get_leitura_notes", lambda user_id, limit=20: [])
    response = portuguese_client.get("/arquivo")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def test_portuguese_shows_a_review_stored_as_errors_with_its_next_focus(portuguese_client, monkeypatch):
    page = _arquivo(portuguese_client, monkeypatch, {"overall_summary": "Bom.", "errors": [PAIR], "next_focus": "Preposições com ir"})
    assert "CORREÇÕES" in page and "eu fui ao mercado" in page and "ir a, not ir em" in page
    assert "PRÓXIMO FOCO" in page and "Preposições com ir" in page


def test_portuguese_still_shows_an_earlier_session_and_each_pair_once(portuguese_client, monkeypatch):
    page = _arquivo(portuguese_client, monkeypatch, {"corrections": [PAIR], "errors": [dict(PAIR)]})
    assert page.count("eu fui ao mercado") == 1
    assert "PRÓXIMO FOCO" not in page


def test_portuguese_has_no_empty_heading_and_escapes_what_the_reviewer_wrote(portuguese_client, monkeypatch):
    page = _arquivo(portuguese_client, monkeypatch, {"overall_summary": "Bom.", "errors": [], "next_focus": "  "})
    assert "CORREÇÕES" not in page and "PRÓXIMO FOCO" not in page
    page = _arquivo(portuguese_client, monkeypatch, {"errors": ["not a pair", {"original": "<b>x</b>", "correction": "y"}]})
    assert "<b>x</b>" not in page and "&lt;b&gt;x&lt;/b&gt;" in page


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page's own script")
def test_german_page_script_shows_both_formats_once_and_the_next_focus():
    source = (ROOT / "domains/german/templates/german_archiv.html").read_text()
    block = re.search(r"const ro = s\.reviewer_output;\n(.*?)\n\s*detail\.innerHTML = html", source, re.S).group(1)
    german = {"original": "ich habe gegangen", "correction": "ich bin gegangen", "explanation": "sein", "type": "grammar", "context": "x"}
    cases = [{"errors": [german], "next_focus": "Perfekt mit sein"}, {"corrections": [german], "errors": [dict(german)]},
             {"errors": [], "next_focus": " "}, {"errors": ["text", {"original": "<i>a</i>", "correction": "b"}]}]
    script = ("const escHtml = t => String(t).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');\n"
              "const out = [];\nfor (const ro0 of " + json.dumps(cases) + ") { const s = {reviewer_output: ro0}; let html = '';\n"
              "const ro = s.reviewer_output;\n" + block + "\nout.push(html); }\nconsole.log(JSON.stringify(out));")
    first, both, empty, unsafe = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
    assert "KORREKTUREN" in first and "ich bin gegangen" in first and "NÄCHSTER FOKUS" in first and "Perfekt mit sein" in first
    assert both.count("ich bin gegangen") == 1 and "NÄCHSTER FOKUS" not in both
    assert empty == ""
    assert "<i>a</i>" not in unsafe and "&lt;i&gt;a&lt;/i&gt;" in unsafe


def test_german_page_reads_both_stored_formats():
    source = (ROOT / "domains/german/templates/german_archiv.html").read_text()
    assert "[ro.corrections, ro.errors]" in source and "ro.next_focus" in source
