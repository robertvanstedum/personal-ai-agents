"""Both language tutors: a transcript that cannot be reviewed is kept and marked not reviewed (Pillar 3 finding F9).

Fixtures only; no reviewer is called. The ten private transcripts of the screen are not here.
"""
import pytest

from core import language_review as lr

ARTICLE = "Markets rose on Tuesday as investors weighed the central bank's latest remarks. " * 12


def test_only_an_empty_transcript_is_refused_before_the_reviewer():
    assert "empty" in lr.transcript_issue([]) and "empty" in lr.transcript_issue([{"speaker": "User", "text": "  "}])
    assert lr.transcript_issue([{"speaker": "User", "text": ARTICLE}]) is None       # pasted text is analysed; the reviewer says if it is practice
    assert lr.transcript_issue([{"speaker": "Robert", "text": "Einen Kaffee, bitte."}]) is None


def test_a_review_that_declines_keeps_its_words_and_nothing_to_carry_forward():
    out = lr.normalise({"reviewable": False, "not_reviewable_reason": "English news article", "overall_summary": "Not German practice.",
                        "errors": [{"original": "a", "correction": "b"}], "next_focus": "Focus on articles"})
    assert out["reviewable"] is False and out["errors"] == [] and out["next_focus"] == "" and out["overall_summary"] == "Not German practice."
    assert lr.status(out) == "not_reviewed" and lr.status({"overall_summary": "an older stored review"}) == "reviewed"


def test_what_the_review_itself_calls_misheard_is_not_a_learner_error():
    out = lr.normalise({"overall_summary": "ok", "errors": [
        {"original": "Kirsche", "correction": "Kirche", "explanation": "Likely misheard by speech recognition."},
        {"original": "ein Semmel", "correction": "eine Semmel", "explanation": "Semmel is feminine.", "source": "learner"},
        {"original": "Guten Tag", "correction": "guten tag", "explanation": "same"}], "next_focus": ""})
    assert [e["original"] for e in out["errors"]] == ["ein Semmel"] and out["recognition_noise"] == ["Kirsche"]
    assert "recognition_noise_moved" in out["review_flags"]


@pytest.mark.parametrize("focus, generic", [("Focus on articles", True), ("Focus on verb conjugation in the past tense", True),
                                           ('Perfekt with sein, as in "ich bin geblieben"', False), ("", False)])
def test_a_next_focus_without_an_example_is_flagged_and_kept_for_reading(focus, generic):
    out = lr.normalise({"overall_summary": "ok", "errors": [], "next_focus": focus})
    assert out["next_focus"] == focus and ("next_focus_generic" in out["review_flags"]) is generic


def test_both_reviewers_get_the_rules_and_the_three_fields():
    import sys
    from pathlib import Path
    for folder in ("domains/german", "domains/portuguese"):
        path = str(Path(__file__).resolve().parents[1] / folder)
        if path not in sys.path:
            sys.path.insert(0, path)
    from domains.german.german_domain import build_review_system_prompt
    from domains.portuguese.review_router import build_review_prompt
    for prompt in (build_review_system_prompt("Ana"), build_review_prompt("Ana")):
        assert '"reviewable": true' in prompt and '"recognition_noise"' in prompt and "must itself be fully grammatical" in prompt
        assert "names one pattern and quotes one example" in prompt and "LEARNER_NAME" not in prompt
        assert prompt.index("fully grammatical") < prompt.index('"reviewable": true')


DECLINED = {"feedback": lr.normalise({"reviewable": False, "not_reviewable_reason": "An English news article.", "overall_summary": "Not practice."}), "model": "grok"}


def test_portuguese_keeps_a_declined_article_marked_not_reviewed(portuguese_client, monkeypatch):
    from domains.portuguese import html_server
    saved, called = [], []
    monkeypatch.setattr(html_server, "_request_user_tier_exact", lambda: "owner")
    monkeypatch.setattr(html_server, "_request_user_id", lambda: 7)
    monkeypatch.setattr(html_server, "_pt_save_conversas_session", lambda uid, row: saved.append(row))
    monkeypatch.setattr(html_server, "_save_session", lambda **kw: None)
    monkeypatch.setattr(html_server, "_update_persona_progress", lambda *a: called.append("progress"))
    import review_router
    monkeypatch.setattr(review_router, "run_review", lambda *a, **k: DECLINED)
    response = portuguese_client.post("/api/pt/review", json={"transcript": ARTICLE, "persona_name": "Ana", "scene": "café"})
    body = response.get_json()
    assert response.status_code == 200 and body["reviewed"] is False and body["feedback"]["reviewable"] is False
    assert len(saved) == 1 and saved[0]["review_status"] == "not_reviewed" and saved[0]["raw_transcript"] == ARTICLE.strip()
    assert called == []                                       # and no progress with the persona


def test_german_keeps_a_declined_article_marked_not_reviewed(german_client, monkeypatch):
    from domains.german import html_server
    saved, called = [], []
    monkeypatch.setattr(html_server, "_de_is_guest", lambda: False)
    monkeypatch.setattr(html_server, "_de_numeric_user_id", lambda: 7)
    monkeypatch.setattr(html_server, "save_review_session", lambda **kw: saved.append(kw) or "2026-12-30_001")
    from providers import review_router
    monkeypatch.setattr(review_router, "run_review", lambda *a, **k: DECLINED)
    response = german_client.post("/api/review", json={"transcript": ARTICLE, "persona_name": "Kellner", "scene": "Café"})
    body = response.get_json()
    assert response.status_code == 200 and body["saved"] is True and body["reviewed"] is False
    assert saved[0]["feedback"]["reviewable"] is False


def test_a_german_session_file_says_itself_that_it_was_not_reviewed(tmp_path, monkeypatch):
    from domains.german import german_domain
    monkeypatch.setattr(german_domain, "_SESSIONS_DIR", tmp_path)
    monkeypatch.setattr(german_domain, "_publish_activity", lambda: None)
    import json
    sid = german_domain.save_review_session(transcript=ARTICLE, persona_name="Kellner", scene="Café", feedback=lr.not_reviewed("x"),
                                            model="grok", source="ki_sitzung", user_id=7)
    stored = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert stored["session_id"] == sid and stored["review_status"] == "not_reviewed" and stored["raw_transcript"]


# ── what the re-review of 30 December still got wrong, now held by fixed code ──
def test_a_form_the_review_lists_as_noise_is_not_also_corrected_as_an_error():
    out = lr.normalise({"overall_summary": "ok", "recognition_noise": ["Fußgängersonn", "Scott"], "errors": [
        {"original": "Es gibt ein Fußgängersonn.", "correction": "Es gibt eine Fußgängerzone.", "explanation": "The term 'Fußgängersonn' is incorrect."},
        {"original": "Scott, äh, ich bitte ein Mineralwasser", "correction": "Ich bitte um ein Mineralwasser", "explanation": "bitten takes um.", "source": "learner"}]}, "de")
    assert [e["correction"] for e in out["errors"]] == ["Ich bitte um ein Mineralwasser"]     # a real error beside a misheard word stays
    assert out["review_flags"] == ["recognition_noise_moved"]


@pytest.mark.parametrize("correction, kept", [("Ich habe in einem Hotel geblieben, aber ich habe auch ein Airbnb.", False),
                                              ("Ich bin in einem Hotel geblieben, aber ich habe auch ein Airbnb.", True),
                                              ("Wir hatten Glück, und dann sind wir gegangen.", True),
                                              ("Ich habe das Auto gefahren.", True)])
def test_a_german_correction_that_keeps_haben_with_a_sein_verb_is_rejected(correction, kept):
    review = {"overall_summary": "ok", "errors": [{"original": "Ich habe in einem Hotel gebleibt.", "correction": correction, "explanation": "participle", "source": "learner"}]}
    assert bool(lr.normalise(review, "de")["errors"]) is kept
    assert bool(lr.normalise(review)["errors"]) is True                                         # the check is German's alone


def test_only_the_german_reviewer_gets_the_german_rule():
    prompt = "x\nSchema:\n{\n}"
    assert "ich habe geblieben" in lr.with_rules(prompt, "Schema:", "de")
    assert "ich habe geblieben" not in lr.with_rules(prompt, "Schema:")


def test_an_item_the_reviewer_marks_as_recognition_is_not_a_learner_error():
    from core import language_review as lr
    out = lr.normalise({"overall_summary": "ok", "next_focus": "", "recognition_noise": ["Fußgängersonn"], "errors": [
        {"original": "in der Fußgängersonn", "correction": "in der Fußgängerzone", "explanation": "wrong word", "source": "recognition"},
        {"original": "ich habe gegangen", "correction": "ich bin gegangen", "explanation": "sein", "source": "learner"}]}, "de")
    assert [e["original"] for e in out["errors"]] == ["ich habe gegangen"]
    assert out["recognition_noise"] == ["Fußgängersonn", "in der Fußgängersonn"]
    assert "recognition_noise_moved" in out["review_flags"]


def test_the_prompt_asks_for_a_decision_on_every_item():
    from core import language_review as lr
    assert 'For EVERY item you put in "errors", add\nthe field "source"' in lr.RULES


@pytest.mark.parametrize("language", ["de", ""])
@pytest.mark.parametrize("source", [None, "", "unclear", 3, "learner?", "learner or recognition", "recognition or learner"])
def test_an_item_without_a_clear_source_is_kept_apart_and_said_to_the_learner(language, source):
    item = {"original": "made up one", "correction": "made up two", "explanation": "wrong word", "source": source}
    if source is None:
        del item["source"]
    sure = {"original": "eine Buch", "correction": "ein Buch", "explanation": "gender", "source": "Learner"}
    got = lr.normalise({"overall_summary": "Good.", "errors": [item, "a bare line", sure]}, language)
    assert got["errors"] == [sure] and got["unconfirmed"] == [item, "a bare line"] and "source_missing" in got["review_flags"]
    assert got["overall_summary"].startswith("Good. 2 possible corrections were left out")
    assert lr.normalise({"overall_summary": "Good.", "errors": [sure]}, language)["overall_summary"] == "Good."
