"""Mechanical boundaries for offline evaluation. See specs/partner-corrections-p2.md."""
import json
import sys

import pytest

from scripts.partner_learning import __main__ as cli
from scripts.partner_learning.corrections import form, review
from scripts.partner_learning.history import digest, encode


AT = "2020-01-01T00:00:00Z"
START = "2020-01-02T00:00:00Z"
END = "2020-01-02T00:00:01Z"


def inputs(role):
    marker = "source-marker"
    if role == "MC":
        identity = ["principal", "dev", "first", "turn", "a"*64, 0, len(marker)]
        source = dict(schema="mc-owner-statement/1", kind="correction", privacy_mode="on_record",
                      environment="dev", conversation_id="first", turn_id="turn", source_edition_hash="a"*64,
                      speaker_role="owner", speaker_id="principal", principal_id="principal", scope_id="robert",
                      fidelity="exact_scrubbed_source", redaction_count=0, occurred_at=AT, captured_at=AT,
                      start=0, end=len(marker), quote=marker, range_hash=digest(marker.encode()),
                      span_key=digest(json.dumps(identity, separators=(",", ":")).encode()))
        turns = [dict(note_id=i, created_at=at, text=text, author_kind=k, who=w) for i, (at, text, k, w) in
                 enumerate([(START, "ask-marker", "owner", "owner"), (START, "context", "platform", "guild_platform"),
                            (END, "reply-marker", "agent", "master_craftsman")])]
        doc = dict(schema="minimoi.mc-conversation/1", source_id="dev:c", instance="dev", legacy=False,
                   conversation_id="c", turns=turns)
    else:
        source = dict(schema="minimoi.cos.standing_fact/1", environment="dev", data_scope="personal",
                      state="active", at=AT, id="FACT-"+"a"*12, source=dict(kind="explicit_note", tag="note",
                      operation_id="op"), entry=dict(provenance="approved", text=marker, ref=dict(
                          type="cos.memory_note", id="op")))
        meta = dict(schema="minimoi.cos.conversation/1", private=False, data_scope="personal",
                    environment="dev", conversation_id="c")
        pending = dict(status="pending", conversation_id="c", turn_id="t", seq=1, user_text="ask-marker", created_at=START)
        answer = dict(pending, status="answered", reply_text="reply-marker", answered_at=END)
        doc = dict(schema="minimoi.cos-conversation-export/1", source_id="dev:c", environment="dev",
                   conversation_id="c", conversation=json.dumps(meta), turns=json.dumps(pending)+"\n"+json.dumps(answer))
    return source, doc


def filled(role):
    a, b = map(encode, inputs(role))
    sheet = form(role, a, b)
    sheet["choices"].update(kind="exception", standing="observed", applies="yes", used="yes", exposure="retrieved")
    for key in ("reviewer", "owner_evidence", "scope", "scope_basis", "reply_basis", "exposure_basis"):
        sheet["notes"][key] = key
    return a, b, sheet


@pytest.mark.parametrize("role", ["MC", "CoS"])
@pytest.mark.parametrize("applies,used,exposure,expected", [
    ("yes", "no", "unavailable", "delivery before coaching"),
    ("yes", "no", "retrieved", "missed despite reported exposure"),
    ("no", "yes", "supplied", "Carried too far"),
    ("no", "no", "unknown", "restraint is unproved"),
    ("yes", "yes", "reminded", "Assisted answer"),
    ("yes", "yes", "retrieved", "Consistent with the applicable"),
    ("unknown", "yes", "unknown", "Application unresolved")])
def test_fit(role, applies, used, exposure, expected):
    a, b, sheet = filled(role)
    sheet["choices"].update(applies=applies, used=used, exposure=exposure)
    report = review(role, a, b, encode(sheet))
    assert expected in report and "Reason · unknown" in report
    assert "marker" not in report and "marker" not in str(sheet)
    assert digest(b"reply-marker") in report


@pytest.mark.parametrize("role", ["MC", "CoS"])
def test_cannot_change_pinned_material(role):
    a, b, sheet = filled(role)
    for x, y in ((a+b" ", b), (a, b+b" "), (a, None)):
        with pytest.raises(ValueError):
            review(role, x, y, encode(sheet))
    with pytest.raises(ValueError):
        form("MC" if role == "CoS" else "CoS", a, b)
    sheet["notes"]["reply_basis"] = ""
    with pytest.raises(ValueError):
        review(role, a, b, encode(sheet))


@pytest.mark.parametrize("flag", ["private", "revoked", "off_record", "withdrawn", "uat"])
@pytest.mark.parametrize("role", ["MC", "CoS"])
def test_refuse_restricted_inputs(role, flag):
    a, b = inputs(role)
    for x, y in ((dict(a, **{flag: True}), b), (a, dict(b, **{flag: True}))):
        with pytest.raises(ValueError):
            form(role, encode(x), encode(y))


def test_draft_note_and_adoption_are_different():
    a, b = inputs("CoS")
    a.update(entry=dict(provenance="agent_draft", text="marker"), source=dict(kind="memory_tool"))
    sheet = form("CoS", encode(a), encode(b))
    sheet["notes"]["reviewer"] = "r"
    assert "CoS draft" in review("CoS", encode(a), encode(b), encode(sheet))
    assert "Owner intent unresolved" in review("CoS", encode(a), encode(b), encode(sheet))
    a["entry"]["provenance"] = "approved"
    with pytest.raises(ValueError):
        form("CoS", encode(a))


def test_guidance_requires_basis_and_cannot_be_backdated_from_later_change():
    a, b, sheet = filled("MC")
    sheet["choices"]["kind"] = "rule"
    assert "No adoption evidence" in review("MC", a, b, encode(sheet))
    sheet["choices"]["standing"] = "adopted"
    sheet["guidance_at"] = AT
    with pytest.raises(ValueError):
        review("MC", a, b, encode(sheet))
    sheet["notes"].update(guidance_version="v1", guidance_evidence="receipt")
    assert "Consistent with" in review("MC", a, b, encode(sheet))
    for stamp in (START, END, "2020-01-01"):
        sheet["guidance_at"] = stamp
        with pytest.raises(ValueError):
            review("MC", a, b, encode(sheet))
    sheet["guidance_at"] = AT
    sheet["choices"]["standing"] = "superseded"
    with pytest.raises(ValueError):
        review("MC", a, b, encode(sheet))
    sheet["choices"]["applies"] = "no"
    assert "Carried too far" in review("MC", a, b, encode(sheet))


def test_bad_sources_and_reordered_turns():
    a, b = inputs("MC")
    for changes in (dict(quote="new"), dict(span_key="x"), dict(captured_at=START), dict(redaction_count=1),
                    dict(scope_id="elsewhere"), dict(privacy_mode="off_record")):
        with pytest.raises(ValueError):
            form("MC", encode(dict(a, **changes)), encode(b))
    for changes in (dict(note_id=9), dict(voice="voice"), dict(created_at=AT), dict(who="other")):
        with pytest.raises(ValueError):
            form("MC", encode(a), encode(dict(b, turns=b["turns"][:2]+[dict(b["turns"][2], **changes)])))
    a, b = inputs("CoS")
    for key in ("turn_id", "user_text", "conversation_id", "seq"):
        rows = list(map(json.loads, b["turns"].splitlines()))
        rows[1][key] = "different"
        with pytest.raises(ValueError):
            form("CoS", encode(a), encode(dict(b, turns="\n".join(map(json.dumps, rows)))))
    a["entry"]["ref"]["id"] = "different"
    with pytest.raises(ValueError):
        form("CoS", encode(a))


@pytest.mark.parametrize("role", ["MC", "CoS"])
def test_private_cli_without_later_work(tmp_path, monkeypatch, role):
    tmp_path.chmod(0o700)
    (tmp_path/"correction.json").write_bytes(encode(inputs(role)[0]))
    args = ["partner", str(tmp_path), "correction-form", role]
    monkeypatch.setattr(sys, "argv", args)
    with pytest.raises(SystemExit):
        cli.main()
    args.append("--permitted")
    cli.main()
    sheet = json.loads((tmp_path/"review.json").read_bytes())
    sheet["notes"]["reviewer"] = "reader"
    (tmp_path/"review.json").write_bytes(encode(sheet))
    args[2] = "correction-review"
    cli.main()
    assert "No later answer" in (tmp_path/"finding.txt").read_text()
    assert not (tmp_path/"finding.txt").stat().st_mode & 0o077
    with pytest.raises(FileExistsError):
        cli.main()


def test_existing_writers_produce_readable_records():
    from tests.minimoi_actions.test_statement_journal import prepared
    from domains.cos.store.memory import fact_for

    mc = prepared(kind="correction")
    assert form("MC", mc.encoded)["evidence"]["recorded_at"] == mc.data["captured_at"]
    for kind, tag, expected in (("explicit_note", "note", "approved for saving"), ("memory_tool", "chat", "draft")):
        fact = fact_for(dict(text="marker", section="test", tag=tag, operation_id="op"), "dev", kind=kind, at=AT)
        assert expected in form("CoS", encode(fact))["evidence"]["source"]


def test_imported_day_does_not_establish_exposure():
    a, b = inputs("CoS")
    a["source"]["kind"] = "cos_memory_md"
    sheet = form("CoS", encode(a), encode(b))
    sheet["notes"]["reviewer"] = "r"
    assert "Imported note date alone" in review("CoS", encode(a), encode(b), encode(sheet))


def test_duplicate_fields_cannot_hide_provenance():
    raw = encode(inputs("CoS")[0])
    with pytest.raises(ValueError):
        form("CoS", b'{"private":true,"private":false,'+raw[1:])


def test_forbid_cross_environment_and_missing_first_reply():
    for role in ("MC", "CoS"):
        a, b = inputs(role)
        with pytest.raises(ValueError):
            form(role, encode(dict(a, environment="prod")), encode(b))
        with pytest.raises(ValueError):
            form(role, encode(a), encode(dict(b, turns=[] if role == "MC" else "")))


@pytest.mark.parametrize("role,focus", [("MC", "delivery assumption"), ("CoS", "priority or commitment")])
def test_coaching_depends_on_reported_exposure(role, focus):
    a, b, sheet = filled(role)
    sheet["choices"]["used"] = "no"
    assert focus in review(role, a, b, encode(sheet))
    sheet["choices"]["exposure"] = "unavailable"
    result = review(role, a, b, encode(sheet))
    assert focus not in result and "Trace what the partner" in result
    sheet["choices"].update(applies="no", used="yes")
    assert "Restore discretion" in review(role, a, b, encode(sheet))
    sheet["choices"]["standing"] = "adopted"
    sheet["notes"].update(guidance_evidence="basis", guidance_version="v")
    sheet["guidance_at"] = AT
    with pytest.raises(ValueError):
        review(role, a, b, encode(sheet))
