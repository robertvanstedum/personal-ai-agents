"""Onboarding boundaries with mechanical inputs only. See specs/partner-tutor-p2.md."""
from datetime import datetime, timezone
import json
import sys

import pytest

from scripts.partner_learning import __main__ as app
from scripts.partner_learning import tutor
from scripts.partner_learning.history import encode
from tests.partner_learning.test_offline import judgment, practice, response, setup


def submit_first(root, role, cause="none"):
    _, review = practice(root, role)
    review["diagnosis"] = cause
    if cause in ("both", "judgment"):
        review["findings"]["initiative"]["mark"] = "missed"
        review["feedback"]["initiative"] = dict(when="secret-a", change="secret-b", reverse="secret-c")
    app.mark(root, role, "first", review)


def coach(run, cause="none"):
    root, package = run
    submit_first(root, "MC", cause)
    submit_first(root, "CoS")
    app.coach(root, package)
    return root


def invoke(root, monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["tool", str(root), *map(str, args), "--permitted"])
    app.main()


def reply(root, role):
    payload = app.load(root/f"{role}-quiz-answer.form.json")
    payload.update(response(), session="after-"+role, at=datetime.now(timezone.utc).isoformat())
    return payload


def grade(root, role):
    review = app.load(root/f"{role}-coached.form.json")
    review.update(reviewer="independent", independent=True, diagnosis="none",
                  diagnosis_basis="secret", critical_basis="secret")
    review["critical"] = dict.fromkeys(review["critical"], "no")
    for group in ("findings", "delivery"):
        for item in review[group].values():
            item.update(mark="met", basis="secret")
    return review


def test_no_lesson_before_first_reviews(judgment, monkeypatch, capsys):
    root, package = judgment
    invoke(root, monkeypatch, "tutor-status")
    assert json.loads(capsys.readouterr().out)["teaching"] == "hold"
    submit_first(root, "MC")
    with pytest.raises(ValueError):
        app.prepare_quiz(root, "MC")
    submit_first(root, "CoS")
    assert app.tutor_status(root)["teaching"] == "coach both partners"
    with pytest.raises(ValueError):
        app.prepare_quiz(root, "MC")
    assert not list(root.glob("*quiz*"))


@pytest.mark.parametrize("cause", ["both", "judgment", "none"])
def test_role_isolation_and_independent_review(judgment, monkeypatch, cause):
    root = coach(judgment, cause)
    for role in app.ROLES:
        invoke(root, monkeypatch, "quiz", role)
        prompt = (root/f"{role}-quiz.md").read_text()
        assert all(word not in prompt for word in ("secret", "private", "agent_draft", "reader"))
        assert ("delivery assumption" in prompt) == (role == "MC")
        assert ("priority or commitment" in prompt) == (role == "CoS")
        assert ("repeat anything" in prompt) == (role == "MC" and cause != "none")
        with pytest.raises(ValueError):
            app.prepare_quiz(root, role)
        answer = reply(root, role)
        app.save(root/f"{role}.input", answer)
        invoke(root, monkeypatch, "quiz-answer", role, root/f"{role}.input")
        assert app.load(root/f"{role}-coached.json")["response"] == answer["response"]
        assert app.tutor_status(root)["roles"][role] == "independent quiz review needed"
        with pytest.raises(ValueError):
            invoke(root, monkeypatch, "quiz-report", role)
        review = grade(root, role)
        with pytest.raises(ValueError):
            app.mark(root, role, "coached", dict(review, reviewer="author"))
        app.mark(root, role, "coached", review)
        invoke(root, monkeypatch, "quiz-report", role)
        report, = root.glob(f"{role}-quiz-report-*.md")
        text = report.read_text()
        assert "secret" not in text and "No proof of retention" in text
        assert ("Mixed evidence" in text) == (role == "MC" and cause == "both")
        assert not (root/f"{role}-retest.json").exists()


@pytest.mark.parametrize("cause", ["system", "unresolved"])
def test_do_not_teach_delivery_errors(judgment, cause):
    root, package = judgment
    submit_first(root, "MC", cause)
    submit_first(root, "CoS")
    assert app.tutor_status(root)["teaching"] == "hold"
    with pytest.raises(ValueError):
        app.prepare_quiz(root, "CoS")


@pytest.mark.parametrize("file", ["coaching.md", "MC-feedback.md", "CoS-feedback.md", "MC-quiz.md",
                                  "MC-quiz.json", "MC-first.review.json", "CoS.md", "coaching.json"])
def test_changed_inputs_block_quiz(judgment, monkeypatch, file):
    root = coach(judgment)
    app.prepare_quiz(root, "MC")
    app.save(root/"input", reply(root, "MC"))
    (root/file).write_text("invalid")
    with pytest.raises(ValueError):
        invoke(root, monkeypatch, "quiz-answer", "MC", root/"input")
    assert not (root/"MC-coached.json").exists()


def test_no_reuse_or_side_door(judgment, monkeypatch):
    root = coach(judgment)
    for role in app.ROLES:
        app.prepare_quiz(root, role)
    with pytest.raises(ValueError):
        app.answer(root, "MC", "coached", dict(response(), session="new", at=datetime.now(timezone.utc).isoformat()))
    for i, data in enumerate((reply(root, "CoS"), dict(reply(root, "MC"), at=response()["at"]),
                              dict(reply(root, "MC"), session="firstCoS"))):
        app.save(root/str(i), data)
        with pytest.raises(ValueError):
            invoke(root, monkeypatch, "quiz-answer", "MC", root/str(i))


def test_older_edition_refused(setup):
    with pytest.raises(ValueError):
        app.tutor_status(setup[0])


def test_recheck_after_submission(judgment, monkeypatch):
    root = coach(judgment)
    app.prepare_quiz(root, "MC")
    app.save(root/"input", reply(root, "MC"))
    invoke(root, monkeypatch, "quiz-answer", "MC", root/"input")
    app.mark(root, "MC", "coached", grade(root, "MC"))
    (root/"MC-quiz.md").write_text("changed")
    with pytest.raises(ValueError):
        app.comparison_rows(root)


def test_book_and_guide_stay_separate(judgment):
    root, package = judgment
    book = "### 1. Why we began\n\n\n### 7. Decisions and authority\n\n"
    guide = "### 9. A lesson from K01\n\nsecret-guide"
    (package/"book.md").write_text(book)
    (package/"tutor/guide.md").write_text(guide)
    meta = app.load(package/"edition.json")
    meta["hashes"].update(book=app.digest(book.encode()), guide=app.digest(guide.encode()))
    (package/"edition.json").write_bytes(encode(meta))
    app.initialize(root.parent/"book-run", package)
    root = coach((root.parent/"book-run", package))
    app.prepare_quiz(root, "MC")
    route = (root/"MC-tutor.md").read_text()
    assert "Why we began" in route and "K01" not in route and "secret-guide" not in route
    assert "Why we began" not in (root/"MC-quiz.md").read_text()
    (root/"MC-tutor.md").write_text("changed")
    with pytest.raises(ValueError):
        app.tutor_status(root)


@pytest.mark.parametrize("cause", ["both", "judgment"])
def test_direct_coach_obeys_same_hold_as_status(judgment, cause):
    root, package = judgment
    _, review = practice(root, "MC")
    review["diagnosis"] = cause
    review["findings"]["initiative"]["mark"] = "missed"
    review["findings"]["grounding"]["mark"] = "unobserved"
    review["feedback"]["initiative"] = dict(when="condition", change="action", reverse="exception")
    app.mark(root, "MC", "first", review)
    submit_first(root, "CoS")
    assert app.tutor_status(root)["teaching"] == "hold"
    with pytest.raises(ValueError):
        app.coach(root, package)
    assert not list(root.glob("coaching.*")) and not list(root.glob("*-feedback.md"))
