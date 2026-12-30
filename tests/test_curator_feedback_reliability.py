import importlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from domains.curator import curator_server


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def feedback_writer_domain(monkeypatch):
    # These tests exercise temporary preference stores, not the host's kernel
    # identity service. Keep real locking/publication and only supply the
    # machine identity, as the library-intake fixtures do.
    from domains.curator import preferences_store
    monkeypatch.setattr(
        preferences_store, "writer_domain",
        lambda: "Linux:11111111-1111-1111-1111-111111111111",
    )


def test_web_feedback_uses_submitted_article_without_ai_or_legacy_output(
    tmp_path, monkeypatch, feedback_writer_domain
):
    feedback = importlib.import_module("domains.curator.curator_feedback")
    prefs_path = tmp_path / "curator_preferences.json"
    logged = []

    monkeypatch.setattr(feedback, "PREFERENCES_FILE", prefs_path)
    monkeypatch.setattr(
        feedback,
        "extract_metadata",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("generic web feedback must not call an LLM")
        ),
    )
    monkeypatch.setattr(feedback, "log_feedback", lambda **kwargs: logged.append(kwargs))

    article = {
        "id": "abc12",
        "title": "A current article",
        "link": "https://example.com/current",
        "source": "Example",
        "category": "fiscal",
    }
    result = curator_server.record_feedback_with_article("save", 4, article)

    assert result == {
        "success": True,
        "message": "Article #4 saved",
        "duplicate": False,
    }
    saved = json.loads(prefs_path.read_text())
    entry = saved["feedback_history"][datetime.now().strftime("%Y-%m-%d")]["saved"][0]
    assert entry["article_id"] == "abc12"
    assert entry["url"] == "https://example.com/current"
    assert entry["your_words"] == "Saved from Daily briefing"
    assert entry["extracted_signals"]["content_type"] == []
    assert len(logged) == 1

    duplicate = curator_server.record_feedback_with_article("save", 4, article)
    saved_again = json.loads(prefs_path.read_text())
    assert duplicate["duplicate"] is True
    assert saved_again["learned_patterns"]["sample_size"] == 1
    assert len(logged) == 1


@pytest.mark.parametrize(
    ("action", "bucket", "message", "note"),
    [
        ("like", "liked", "Article #2 liked", "Liked from Daily briefing"),
        ("dislike", "disliked", "Article #2 passed", "Passed from Daily briefing"),
        ("save", "saved", "Article #2 saved", "Saved from Daily briefing"),
    ],
)
def test_each_daily_feedback_action_is_persisted(
    action, bucket, message, note, tmp_path, monkeypatch, feedback_writer_domain
):
    feedback = importlib.import_module("domains.curator.curator_feedback")
    prefs_path = tmp_path / "curator_preferences.json"
    monkeypatch.setattr(feedback, "PREFERENCES_FILE", prefs_path)
    monkeypatch.setattr(feedback, "log_feedback", lambda **kwargs: None)

    result = curator_server.record_feedback_with_article(action, 2, {
        "hash_id": f"{action}-article",
        "title": "A current article",
        "url": "https://example.com/current",
        "source": "Example",
        "category": "fiscal",
    })

    assert result["success"] is True
    assert result["message"] == message
    saved = json.loads(prefs_path.read_text())
    entry = saved["feedback_history"][datetime.now().strftime("%Y-%m-%d")][bucket][0]
    assert entry["article_id"] == f"{action}-article"
    assert entry["your_words"] == note


def test_feedback_templates_use_current_payload_and_background_scan_routes():
    daily = (ROOT / "domains/curator/templates/curator_briefing.html").read_text()
    library = (ROOT / "domains/curator/templates/curator_library.html").read_text()

    assert "hash_id:  hashId" in daily
    assert "url:      row.dataset.url" in daily
    assert "/api/research/generate-scan" in daily
    assert "/api/research/generate-scan/status" in daily
    assert "/deepdive" not in daily and "article:" not in daily.split("generate-scan'")[1].split("})")[0]

    assert "Create scan →" in library
    assert "/api/research/generate-scan" in library
    assert "/api/research/generate-scan/status" in library
    assert "/deepdive" not in library and "article: diveArticle" not in library
    # An older Scan that did not read the article is labelled, and does not hide the button for a new one.
    assert "View scan (not read)" in library and "if (a.hash_id && !a.scan_read)" in library
    for page in ("briefing_render.py", "curator_latest.html", "curator_briefing.html"):
        text = (ROOT / "domains/curator" / page).read_text()
        assert "deepdive?" not in text and "fetch('/api/research/generate-scan'" in text


def test_stale_briefing_uses_file_date_instead_of_today(tmp_path, monkeypatch):
    latest = tmp_path / "curator_latest.json"
    latest.write_text(json.dumps([{
        "title": "Stale but valid",
        "link": "https://example.com/stale",
        "source": "Example",
        "category": "other",
    }]))
    generated = datetime(2026, 7, 23, 16, 0, tzinfo=timezone.utc)
    os.utime(latest, (generated.timestamp(), generated.timestamp()))
    monkeypatch.setattr(curator_server, "_DATA_DIR", tmp_path)

    _, day, date_label, _, briefing_date = curator_server._load_briefing_articles()

    assert day == "Thursday"
    assert date_label == "July 23, 2026"
    assert briefing_date == "2026-07-23"


def test_production_deploy_refreshes_host_curator_cron_scripts():
    workflow = (ROOT / ".github/workflows/deploy.yml").read_text()
    curator_cron = (ROOT / "scripts/run_curator_cron_ec2.sh").read_text()
    scoped_deploy = (
        ROOT / "scripts/operations/deploy_scoped_release.sh"
    ).read_text()

    for variable, path in (
        ("CURATOR_CRON", "scripts/run_curator_cron_ec2.sh"),
        ("INTELLIGENCE_CRON", "scripts/run_intelligence_cron_ec2.sh"),
        ("CURATOR_CRON_SETUP", "scripts/setup_ec2_cron.sh"),
    ):
        assert f"{variable}=$(base64 -w 0 {path})" in workflow

    assert "SCOPED_DEPLOY=$(gzip -9 -c scripts/operations/deploy_scoped_release.sh | base64 -w 0)" in workflow
    assert "runuser -u ec2-user -- /opt/minimoi/scripts/setup_ec2_cron.sh" in scoped_deploy
    assert "python -m scripts.x.x_pull_incremental" in curator_cron
    assert "python domains/curator/curator_rss_v2.py" in curator_cron
    assert "python core/telegram/telegram_bot.py --send" in curator_cron


def test_intelligence_script_exposes_repo_root_when_launched_by_file_path(tmp_path):
    script = ROOT / "domains/curator/curator_intelligence.py"
    check = (
        "import importlib.util, runpy; "
        f"runpy.run_path({str(script)!r}); "
        "assert importlib.util.find_spec('core.get_secret') is not None"
    )

    result = subprocess.run(
        [sys.executable, "-I", "-c", check],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr


def test_library_lists_bookmarks_from_the_history_file_every_writer_uses(tmp_path, monkeypatch):
    # #305: /api/library read CURATOR_DATA_DIR/curator_history.json, a file no
    # writer touches, so production's bookmarks never appeared in the Library.
    assert curator_server.HISTORY_PATH == curator_server.REPO_ROOT / "curator_history.json"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    history = tmp_path / "curator_history.json"
    history.write_text(json.dumps({
        "abc12": {
            "url": "https://example.com/kept",
            "title": "Bookmarked article",
            "source": "Example",
            "bookmarked": True,
            "bookmark_date": "2026-10-14",
            "appearances": [{"date": "2026-10-14", "rank": 1, "score": 9}],
        },
        "def34": {"url": "https://example.com/seen", "title": "Only seen", "appearances": []},
    }))
    before = history.read_bytes()
    monkeypatch.setattr(curator_server, "_DATA_DIR", data_dir)
    monkeypatch.setattr(curator_server, "HISTORY_PATH", history)

    response = curator_server.app.test_client().get("/api/library")

    assert response.status_code == 200
    urls = [a["url"] for a in response.get_json()["articles"]]
    assert urls == ["https://example.com/kept"]
    assert history.read_bytes() == before
