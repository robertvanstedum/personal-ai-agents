"""Check ongoing performance without granting rights. See specs/partner-competence-p2.md."""
from datetime import datetime, timedelta, timezone

import pytest

from scripts.partner_learning import __main__ as app, competence, transfer
from scripts.partner_learning.history import digest, encode
from tests.partner_learning.test_offline import judgment, setup
from tests.partner_learning.test_partner_transfer import exported, filled, prepare
from tests.partner_learning.test_tutor import invoke


def inputs(run, role="MC"):
    root = prepare(run, role)
    rows = app.comparison_rows(root)
    meta = app.load(root/"edition.json")
    entries = {}
    for kind in transfer.CONDITIONS:
        doc = exported(role, kind)
        e = transfer.observation(rows, role, kind, encode(doc) + b"\n")
        r = filled(e)
        entries[kind] = (e, r)
        app.save(root/f"{role}-transfer-{kind}.json", doc)
        app.save(root/f"{role}-transfer-{kind}.review.json", r)
    obs = competence.form(role, meta, rows, entries)
    obs["observed"].update(persona="test", policy="test")
    now = datetime.now(timezone.utc)
    obs.update(reviewer="independent", independent=True, basis="private", observation="supported",
               reviewed_at=now.isoformat(), reassess_at=(now+timedelta(hours=1)).isoformat())
    current = competence.current_form(obs)
    current.update(profile=obs["observed"].copy(), withdrawn=False, as_of=now.isoformat(), basis="secret")
    return role, meta, rows, entries, obs, current


@pytest.mark.parametrize("role", ["MC", "CoS"])
def test_files_and_no_disclosure(judgment, role, monkeypatch):
    root = judgment[0]
    args = inputs(judgment, role)
    obs, current = args[-2:]
    app.save(root/"observation", obs)
    app.save(root/"current", current)
    invoke(root, monkeypatch, "competence-form", role)
    invoke(root, monkeypatch, "competence-current", role, root/"observation")
    invoke(root, monkeypatch, "quality-report", role, root/"observation", root/"current")
    report, = root.glob(f"{role}-quality-*.md")
    draft, = root.glob("quality-disclosure-review-*.md")
    assert "Supported at recorded check" in report.read_text()
    assert all(word not in draft.read_text() for word in ("private", "secret", role, "test", "independent", "supported"))
    assert "2 of 2" in draft.read_text()
    assert not list(root.glob("*qualification*"))


@pytest.mark.parametrize("key", ["persona", "policy", "environment", "runtime", "guidance"])
def test_change_needs_reassessment(judgment, key):
    args = inputs(judgment)
    args[-1]["profile"][key] = "changed"
    assert competence.check(*args) == "configuration changed"
    args[-1]["profile"][key] = ""
    assert competence.check(*args) == "configuration unverified"


def test_withdrawal_unavailability_and_expiry(judgment):
    args = inputs(judgment)
    obs, current = args[-2:]
    current["withdrawn"] = True
    assert competence.check(*args) == "withdrawn"
    current["withdrawn"] = None
    assert competence.check(*args) == "withdrawal status unknown"
    current["withdrawn"] = False
    obs["reassess_at"] = datetime.now(timezone.utc).isoformat()
    current["observation_sha256"] = digest(encode(obs))
    assert competence.check(*args) == "reassessment due"


def test_no_self_award_grade_replay_or_missing_evidence(judgment):
    args = inputs(judgment)
    entries, obs, current = args[-3:]
    for reviewer in ("author", "MC", "CoS"):
        with pytest.raises(ValueError):
            competence.check(*args[:-2], dict(obs, reviewer=reviewer), current)
    del entries["ready"]
    with pytest.raises(ValueError):
        competence.check(*args)
    obs["evidence"] = competence.form(*args[:4])["evidence"]
    current["observation_sha256"] = digest(encode(obs))
    assert competence.check(*args) == "evidence incomplete"


def test_assistance_cannot_be_overridden(judgment):
    args = inputs(judgment)
    entries, obs, current = args[-3:]
    entries["gap"][1]["checks"]["no_answer_hints"]["finding"] = "no"
    obs["evidence"] = competence.form(*args[:4])["evidence"]
    current["observation_sha256"] = digest(encode(obs))
    assert competence.check(*args) == "review transfer evidence"
