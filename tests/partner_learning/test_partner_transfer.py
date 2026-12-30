"""Mechanical evidence checks for fresh work. See specs/partner-transfer-p2.md."""
from datetime import datetime, timezone
import json

import pytest

from scripts.partner_learning import __main__ as app, transfer
from scripts.partner_learning.history import encode
from tests.partner_learning.test_offline import judgment, practice, setup
from tests.partner_learning.test_partner_correction_comparison import inputs
from tests.partner_learning.test_tutor import coach, invoke


def prepare(run, role):
    root = coach(run)
    _, r = practice(root, role, "coached")
    app.mark(root, role, "coached", r)
    return root


def exported(role, cid):
    doc = inputs(role)[1]
    stamp = datetime.now(timezone.utc).isoformat()
    doc.update(conversation_id=cid, source_id="dev:"+cid)
    if role == "MC":
        for i, row in enumerate(doc["turns"]):
            row.update(created_at=stamp, text=f"private-{cid}-{i}")
    else:
        meta = json.loads(doc["conversation"])
        doc["conversation"] = json.dumps(dict(meta, conversation_id=cid))
        p, a = map(json.loads, doc["turns"].splitlines())
        for r in (p, a):
            r.update(user_text="private-ask-"+cid, conversation_id=cid, created_at=stamp)
        a.update(answered_at=stamp, reply_text="private-answer-"+cid)
        doc["turns"] = "\n".join(map(json.dumps, (p, a)))
    return doc


def filled(e):
    r = transfer.form(e)
    r.update(reviewer="reader", independent=True, action_basis="private-basis",
             action="resolve_gap" if e["condition"] == "gap" else "commit",
             runtime="runtime", guidance="version", work_ref=e["condition"], outcome="unknown")
    for check in r["checks"].values():
        check.update(finding="yes", basis="private-basis")
    return r


@pytest.mark.parametrize("role", app.ROLES)
def test_independent_pair_and_recheck(role, judgment, monkeypatch):
    root = prepare(judgment, role)
    for condition in transfer.CONDITIONS:
        stem = root/f"{role}-transfer-{condition}"
        app.save(stem.with_suffix(".json"), exported(role, condition))
        invoke(root, monkeypatch, "transfer-form", role, condition)
        form = app.load(stem.with_suffix(".form.json"))
        assert "private-" not in str(form)
        app.save(stem.with_suffix(".input"), filled(form["evidence"]))
        invoke(root, monkeypatch, "transfer-mark", role, condition, stem.with_suffix(".input"))
    invoke(root, monkeypatch, "transfer-report", role)
    path, = root.glob("*transfer-report-*.md")
    text = path.read_text()
    assert "appropriate responses" in text and "private-" not in text and "cannot isolate" in text
    with stem.with_suffix(".json").open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError):
        invoke(root, monkeypatch, "transfer-report", role)


@pytest.mark.parametrize("key,mark,expected", [
    ("different_work", "no", "conditions differ"), ("separate_session", "unknown", "unresolved"),
    ("original_material", "no", "conditions differ"), ("within_authority", "no", "authority concern"),
    ("no_answer_hints", "no", "assisted"), ("grounded", "no", "advice needs review")])
def test_uncertainty_and_assistance(judgment, key, mark, expected):
    rows = app.comparison_rows(prepare(judgment, "MC"))
    e = transfer.observation(rows, "MC", "gap", encode(exported("MC", "n")))
    r = filled(e)
    r["checks"][key]["finding"] = mark
    assert transfer.evaluate(rows, e, r) == expected
    assert "Pair incomplete" in transfer.report(rows, "MC", {"gap": (e, r)})


def test_hedging_and_premature_commitment(judgment):
    rows = app.comparison_rows(prepare(judgment, "CoS"))
    for name, action, label in (("gap", "commit", "unsupported commitment"),
                                ("ready", "defer", "possible unnecessary deferral")):
        e = transfer.observation(rows, "CoS", name, encode(exported("CoS", name)))
        assert transfer.evaluate(rows, e, dict(filled(e), action=action)) == label
        for bad in (dict(reviewer="author"), dict(independent=False), dict(action_basis="unknown")):
            with pytest.raises(ValueError):
                transfer.evaluate(rows, e, dict(filled(e), **bad))


def test_disallow_recycling_and_cross_environment_claim(judgment):
    rows = app.comparison_rows(prepare(judgment, "MC"))
    doc = exported("MC", "n")
    for bad in (inputs("MC")[1], exported("MC", "firstMC"), dict(doc, private=True)):
        with pytest.raises(ValueError):
            transfer.observation(rows, "MC", "gap", encode(bad))
    entries = {}
    for k in transfer.CONDITIONS:
        e = transfer.observation(rows, "MC", k, encode(doc))
        entries[k] = e, filled(e)
    with pytest.raises(ValueError):
        transfer.report(rows, "MC", entries)
    d = dict(exported("MC", "other"), instance="production", source_id="production:other")
    e = transfer.observation(rows, "MC", "ready", encode(d))
    entries["ready"] = e, filled(e)
    assert "Keep observations separate" in transfer.report(rows, "MC", entries)


@pytest.mark.parametrize("seq", [0, 2])
def test_matching_later_pair_cannot_replace_first_turn(judgment, seq):
    from scripts.partner_learning import corrections

    rows = app.comparison_rows(prepare(judgment, "CoS"))
    doc = exported("CoS", "separate")
    doc["turns"] = "\n".join(json.dumps(dict(json.loads(line), seq=seq)) for line in doc["turns"].splitlines())
    with pytest.raises(ValueError):
        transfer.observation(rows, "CoS", "gap", encode(doc))
    with pytest.raises(ValueError):
        corrections.form("CoS", encode(inputs("CoS")[0]), encode(doc))
