"""Mechanical receipt checks only. See specs/partner-answer-evidence-p2.md."""
from copy import deepcopy

import pytest

from scripts.partner_learning.history import encode
from scripts.partner_learning.returns import review
from tests.partner_learning.test_tutor import invoke

START = "2026-12-30T10:00:00Z"
LIMIT = "2026-12-30T10:03:00Z"
END = "2026-12-30T10:04:00Z"
AFTER = "2026-12-30T10:05:00Z"


def packet():
    data = dict(schema="partner-returns/1", assessment_permitted=True, cutoff=AFTER,
                turns=[], receipts=[], evidence=[])
    for role in ("MC", "CoS"):
        key = dict(installation="private-installation", role=role, environment="staging",
                   request_sha256="1"*64, conversation=role+"-c", turn=role+"-t",
                   access_current=True, evaluation_allowed=True)
        data["turns"].append(dict(key, started=START, deadline=LIMIT))
        data["receipts"].append(dict(key, kind="completed", at=END, answer_sha256="2"*64))
        data["evidence"].append(dict(key, observed=START, reached=LIMIT, origin_sha256="3"*64,
                                     revision_sha256="4"*64, route="search", complete=True))
    return data


def check(p):
    return review(encode(p))[0]


def test_private_files_and_repeated_evidence(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    data = packet()
    data["evidence"].append(dict(data["evidence"][0], route="owner", complete=False))
    data["evidence"].append(deepcopy(data["evidence"][0]))
    data["evidence"].append(dict(data["evidence"][0], reached=AFTER, route="briefing"))
    result = check(data)
    assert result["shared_observations"] == 1
    mc = result["roles"]["MC"]
    assert mc["completion"] == "late" and mc["delivery"] == "unknown"
    assert mc["evidence"]["routes"] == {"search": 1, "owner": 1}
    assert mc["evidence"]["incomplete"] == mc["evidence"]["distinct_observations"] == 1
    path = tmp_path/"packet.json"
    path.write_bytes(encode(data))
    invoke(tmp_path, monkeypatch, "answer-evidence", path)
    for ext in ("md", "json"):
        report = next(tmp_path.glob("returns-*."+ext))
        assert report.stat().st_mode & 0o077 == 0 and "private-installation" not in report.read_text()


@pytest.mark.parametrize("key", ["conversation", "turn", "role", "request_sha256"])
def test_unmatched_never_becomes_an_answer(key):
    p = packet()
    p["receipts"][0][key] = {"role": "CoS", "request_sha256": "a"*64}.get(key, "different")
    assert check(p)["roles"]["MC"]["completion"] == "unknown"


@pytest.mark.parametrize("field,value", [("installation","new"), ("environment","production"),
                                          ("private",True), ("access_current",False), ("revoked",True),
                                          ("off_record",True), ("evaluation_allowed",False)])
def test_boundary(field, value):
    p = packet()
    p["evidence"][0][field] = value
    with pytest.raises(ValueError):
        check(p)


def test_delivery_requires_same_answer_and_time():
    p = packet()
    p["receipts"][0]["at"] = LIMIT
    p["receipts"].append(dict(p["receipts"][0], kind="delivered", at=END))
    answer = check(p)["roles"]["MC"]
    assert answer["delivery"] == "matched" and answer["completion"] == "within window"
    p["receipts"][-1]["answer_sha256"] = "9"*64
    assert check(p)["roles"]["MC"]["delivery"] == "ambiguous"
    p["receipts"].append(deepcopy(p["receipts"][0]))
    ambiguous = check(p)["roles"]["MC"]
    assert ambiguous["completion"] == "ambiguous" and "answer_sha256" not in ambiguous
    assert not ambiguous["retry_authorised"]


def test_only_know_what_had_arrived():
    p = packet()
    p["cutoff"] = LIMIT
    assert check(p)["shared_observations"] is None
    p["receipts"].append(dict(p["receipts"][0], at=START, kind="working"))
    assert check(p)["roles"]["MC"]["completion"] == "last seen working"
    p["receipts"][-1]["kind"] = "failed"
    assert check(p)["roles"]["MC"]["completion"] == "failure reported"
    p["cutoff"] = AFTER
    assert check(p)["roles"]["MC"]["completion"] == "ambiguous"
    with pytest.raises(ValueError):
        review(b'{"schema":"a","schema":"b"}')


@pytest.mark.parametrize("flag", ["revoked", "withdrawn", "off_record", "private"])
def test_restricted_packet(flag):
    with pytest.raises(ValueError):
        check(dict(packet(), **{flag: True}))


def test_shared_observation_has_one_original_time():
    p = packet()
    p["evidence"][0]["observed"] = LIMIT
    with pytest.raises(ValueError):
        check(p)


def test_work_resuming_or_multiple_unresolved_deliveries():
    p = packet()
    first = p["receipts"][0]
    first["kind"] = "failed"
    p["receipts"].append(dict(first, kind="working", at=AFTER))
    assert check(p)["roles"]["MC"]["completion"] == "ambiguous"
    first["kind"] = p["receipts"][-1]["kind"] = "delivered"
    p["receipts"][-1]["answer_sha256"] = "b"*64
    assert check(p)["roles"]["MC"]["delivery"] == "ambiguous"
