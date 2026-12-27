"""Keep every Portuguese conversation and every PT/DE writing text (specs/keep-all-tutor-sessions.md).

Synthetic files under tmp_path only. No host, live database, or real session.
"""
from __future__ import annotations

import multiprocessing
import json
import os
import shutil
import subprocess
import threading
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import pytest


@pytest.fixture
def pt(tmp_path, monkeypatch):
    from domains.portuguese import html_server

    monkeypatch.setattr(html_server, "_PT_DATA_DIR", tmp_path)
    monkeypatch.setattr(html_server, "_publish_activity", lambda: None)
    html_server.app.config.update(TESTING=True)
    return html_server


@pytest.fixture
def de(tmp_path, monkeypatch):
    import german_domain
    from domains.german import html_server

    monkeypatch.setattr(german_domain, "GERMAN_STATE_DIR", tmp_path)
    monkeypatch.setattr(german_domain, "_publish_activity", lambda: None)
    html_server.app.config.update(TESTING=True)
    return german_domain, html_server


def _pt_writing(pt, n, user_id=7):
    first = None
    for i in range(n):
        entry = pt._pt_save_writing_entry(user_id, "diario", f"pt-writing-{i}")
        if first is None:
            first = entry
    return first


def _pt_sessions(pt, n, user_id=7):
    first = None
    for i in range(n):
        row = {
            "id": f"pt_cs_{i:03d}",
            "user_id": user_id,
            "created_at": f"2026-01-01T00:{i:02d}:00",
            "date": "2026-01-01",
            "persona": "Maria",
            "scenario": f"pt-session-{i}",
        }
        pt._pt_save_conversas_session(user_id, row)
        if first is None:
            first = row
    return first


def test_portuguese_writing_keeps_more_than_fifty(pt):
    first = _pt_writing(pt, 51)
    path = pt._writing_sessions_path(7)
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == 51
    assert entries[0]["id"] == first["id"]
    assert entries[0]["text_original"] == "pt-writing-0"


def test_portuguese_conversations_keep_more_than_one_hundred(pt):
    first = _pt_sessions(pt, 101)
    path = pt._conversas_sessions_path(7)
    sessions = json.loads(path.read_text(encoding="utf-8"))["sessions"]
    assert len(sessions) == 101
    assert sessions[0] == first


def test_german_writing_keeps_more_than_fifty(de):
    german_domain, _ = de
    first = german_domain.save_writing_entry("tagebuch", "de-writing-0", user_id=7)
    for i in range(1, 51):
        german_domain.save_writing_entry("tagebuch", f"de-writing-{i}", user_id=7)
    path = german_domain._writing_sessions_path(7)
    entries = json.loads(path.read_text(encoding="utf-8"))["entries"]
    assert len(entries) == 51
    assert entries[0]["id"] == first["id"]
    assert entries[0]["text_original"] == "de-writing-0"


def test_portuguese_damaged_writing_file_is_left_and_save_fails(pt):
    path = pt._writing_sessions_path(7)
    path.parent.mkdir(parents=True)
    path.write_text("{torn", encoding="utf-8")
    before = path.read_bytes()
    client = pt.app.test_client()
    response = client.post(
        "/api/pt/escrita/save",
        json={"text": "novo", "mode": "diario"},
        headers={"X-Minimoi-Auth-Id": "7"},
    )
    assert response.status_code == 500
    payload = response.get_json()
    assert payload["ok"] is False
    assert payload.get("error")
    assert path.read_bytes() == before


def test_portuguese_damaged_conversation_file_is_left_and_save_fails(pt):
    path = pt._conversas_sessions_path(7)
    path.parent.mkdir(parents=True)
    path.write_text("{torn", encoding="utf-8")
    before = path.read_bytes()
    with pytest.raises(OSError, match="unreadable"):
        pt._pt_save_conversas_session(7, {"id": "pt_cs_new", "scenario": "nova"})
    assert path.read_bytes() == before


def test_german_damaged_writing_file_is_left_and_page_says_not_saved(de):
    german_domain, html_server = de
    path = german_domain._writing_sessions_path(7)
    path.parent.mkdir(parents=True)
    path.write_text("{torn", encoding="utf-8")
    before = path.read_bytes()
    response = html_server.app.test_client().post(
        "/api/write-save",
        json={"mode": "tagebuch", "text_original": "Hallo neu"},
        headers={"X-Minimoi-Auth-Id": "7"},
    )
    assert response.status_code == 500
    assert response.get_json() == {"ok": False, "error": "the text was not saved"}
    assert path.read_bytes() == before


def test_german_writing_handlers_require_ok_before_saved():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run(
        [node, str(root / "tests" / "test_german_schreiben_save.mjs")],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "28 writing save handler cases passed" in done.stdout


def _process_save_conversas(payload):
    data_dir, label = payload
    os.environ["PORTUGUESE_DATA_DIR"] = data_dir
    from domains.portuguese import html_server

    html_server._publish_activity = lambda: None
    html_server._pt_save_conversas_session(
        7,
        {"id": label, "scenario": label, "created_at": "2026-01-01T00:00:00"},
    )


def test_portuguese_concurrent_writing_saves_are_both_kept(pt):
    barrier = threading.Barrier(8)
    errors = []

    def save(label):
        try:
            barrier.wait(timeout=5)
            pt._pt_save_writing_entry(7, "diario", label)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(save, [f"concurrent-pt-{i}" for i in range(8)]))
    assert errors == []
    entries = json.loads(pt._writing_sessions_path(7).read_text(encoding="utf-8"))["entries"]
    texts = [e["text_original"] for e in entries]
    assert len(entries) == 8
    assert set(texts) == {f"concurrent-pt-{i}" for i in range(8)}


def test_portuguese_concurrent_conversation_saves_are_both_kept(pt):
    barrier = threading.Barrier(8)
    errors = []

    def save(label):
        try:
            barrier.wait(timeout=5)
            pt._pt_save_conversas_session(
                7,
                {"id": label, "scenario": label, "created_at": f"2026-01-01T00:00:{label[-1]}"},
            )
        except Exception as exc:
            errors.append(exc)

    labels = [f"concurrent-cs-{i}" for i in range(8)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(save, labels))
    assert errors == []
    sessions = json.loads(pt._conversas_sessions_path(7).read_text(encoding="utf-8"))["sessions"]
    assert len(sessions) == 8
    assert {s["scenario"] for s in sessions} == set(labels)


def test_portuguese_concurrent_conversations_from_two_processes(tmp_path):
    data_dir = str(tmp_path)
    labels = ["process-cs-a", "process-cs-b"]
    # Fresh processes, not forked ones: a forked child inherits a page module already imported for another data folder
    # (Linux forks by default), so it saved outside tmp_path, into the checkout, and this test found no file.
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as pool:
        list(pool.map(_process_save_conversas, [(data_dir, label) for label in labels]))
    saved = json.loads(
        (tmp_path / "conversas_sessions" / "user_7.json").read_text(encoding="utf-8")
    )["sessions"]
    assert {s["scenario"] for s in saved} == set(labels)
    assert len(saved) == 2


def test_german_concurrent_writing_saves_are_both_kept(de):
    german_domain, _ = de
    barrier = threading.Barrier(8)
    errors = []

    def save(label):
        try:
            barrier.wait(timeout=5)
            german_domain.save_writing_entry("tagebuch", label, user_id=7)
        except Exception as exc:
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(save, [f"concurrent-de-{i}" for i in range(8)]))
    assert errors == []
    entries = json.loads(german_domain._writing_sessions_path(7).read_text(encoding="utf-8"))["entries"]
    texts = [e["text_original"] for e in entries]
    assert len(entries) == 8
    assert set(texts) == {f"concurrent-de-{i}" for i in range(8)}


def _write_pt_lists(pt, n, user_id):
    sessions = [
        {
            "id": f"pt_cs_{i:03d}",
            "user_id": user_id,
            "created_at": f"2026-01-01T00:{i:02d}:00",
            "date": "2026-01-01",
            "persona": "Maria",
            "scenario": f"pt-session-{i}",
        }
        for i in range(n)
    ]
    entries = [
        {
            "id": f"pt_ws_{i:03d}",
            "user_id": user_id,
            "created_at": f"2026-01-01T01:{i:02d}:00",
            "timestamp": f"2026-01-01T01:{i:02d}:00",
            "mode": "diario",
            "text_original": f"pt-writing-{i}",
        }
        for i in range(n)
    ]
    s_path = pt._conversas_sessions_path(user_id)
    w_path = pt._writing_sessions_path(user_id)
    s_path.parent.mkdir(parents=True, exist_ok=True)
    w_path.parent.mkdir(parents=True, exist_ok=True)
    s_path.write_text(json.dumps({"sessions": sessions}, indent=2), encoding="utf-8")
    w_path.write_text(json.dumps({"entries": entries}, indent=2), encoding="utf-8")


def test_portuguese_pages_and_sessions_list_stay_short_for_visitor(pt):
    _write_pt_lists(pt, 12, user_id=None)
    shown_sessions = pt._pt_get_conversas_sessions(None, limit=5)
    shown_writing = pt._pt_get_writing_sessions(None, limit=5)
    assert [s["scenario"] for s in shown_sessions] == [f"pt-session-{i}" for i in range(11, 6, -1)]
    assert [e["text_original"] for e in shown_writing] == [f"pt-writing-{i}" for i in range(11, 6, -1)]
    client = pt.app.test_client()
    conversas = client.get("/conversas")
    escrita = client.get("/escrita")
    arquivo = client.get("/arquivo")
    sessions_api = client.get("/api/pt/sessions")
    assert conversas.status_code == 200
    assert escrita.status_code == 200
    assert arquivo.status_code == 200
    body = conversas.get_data(as_text=True)
    assert "pt-session-11" in body
    assert "pt-session-0" not in body
    escrita_body = escrita.get_data(as_text=True)
    assert "pt-writing-11" in escrita_body
    assert "pt-writing-0" not in escrita_body
    listed = sessions_api.get_json()
    assert len(listed) == 5
    assert listed[0]["scenario"] == "pt-session-11"


def test_portuguese_archive_stays_short_for_signed_in_user(pt, monkeypatch):
    monkeypatch.setattr(pt, "_db_conn", lambda: (_ for _ in ()).throw(RuntimeError("no db")))
    _write_pt_lists(pt, 15, user_id=7)
    assert len(pt._pt_get_conversas_sessions(7, limit=10)) == 10
    assert len(pt._pt_get_writing_sessions(7, limit=10)) == 10
    monkeypatch.setattr(pt, "_request_user_id", lambda: 7)
    arquivo = pt.app.test_client().get("/arquivo")
    assert arquivo.status_code == 200
    body = arquivo.get_data(as_text=True)
    assert "pt-session-14" in body
    assert "pt-session-0" not in body
    assert "pt-writing-14" in body
    assert "pt-writing-0" not in body


def test_german_pages_stay_short_signed_in_and_empty_for_visitor(de):
    german_domain, html_server = de
    path = german_domain._writing_sessions_path(7)
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "entries": [
                    {
                        "id": f"ws_{i:03d}",
                        "user_id": 7,
                        "mode": "tagebuch",
                        "text_original": f"de-writing-{i}",
                        "timestamp": f"2026-01-01T02:{i:02d}:00",
                    }
                    for i in range(12)
                ]
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    assert [e["text_original"] for e in german_domain.get_writing_sessions(user_id=7, limit=10)] == [
        f"de-writing-{i}" for i in range(11, 1, -1)
    ]
    visitor = html_server.app.test_client().get("/schreiben")
    assert visitor.status_code == 200
    assert "de-writing-0" not in visitor.get_data(as_text=True)
    signed = html_server.app.test_client().get("/schreiben", headers={"X-Minimoi-Auth-Id": "7"})
    assert signed.status_code == 200
    signed_body = signed.get_data(as_text=True)
    assert "de-writing-11" in signed_body
    assert "de-writing-0" not in signed_body
    archiv = html_server.app.test_client().get("/archiv", headers={"X-Minimoi-Auth-Id": "7"})
    assert archiv.status_code == 200
    archiv_body = archiv.get_data(as_text=True)
    assert "de-writing-11" in archiv_body
    # Archive shows 50; 12 entries all appear, including the first.
    assert "de-writing-0" in archiv_body
