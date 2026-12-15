"""MC, real host inspector and scoped canonical HTTP API. No outside data or paid calls."""
from dataclasses import replace
import json
import shutil
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.mc_tools import card_reads, host_files, staging_receipt, technical_partner as tp
from services.partnership_tasks.client import TaskClient, TaskServiceUnavailable
from services.partnership_tasks.http_api import create_app
from tests.cos.test_cos_tasks_e2e import Session
from tests.mc_tools.test_host_reader import H
from tests.partnership.test_build_item import caller
from tests.partnership.test_helper_ask import rig  # noqa: F401

COMMIT = "f" * 40


@pytest.fixture
def dev(monkeypatch):
    for key, val in dict(MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                         MINIMOI_MC_TOOLS_ENV="dev", BASE_URL="https://dev.minimoi.ai").items():
        monkeypatch.setenv(key, val)
    assert card_reads.enabled()


@pytest.fixture
def installed(dev, tmp_path, monkeypatch):
    for name in tp.MODULES:
        destination = tmp_path / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(tp.ROOT / name, destination)
    tp.package(tmp_path, COMMIT)
    monkeypatch.setattr(tp, "ROOT", tmp_path)
    monkeypatch.setattr(staging_receipt, "read", lambda: {"commit": COMMIT})
    return tmp_path / tp.BUNDLE


def test_reviewed_documents_and_manifest(installed, monkeypatch):
    inspect = staging_receipt.guidance("Inspect release files")
    assert inspect.count("SHA-256 matched") == len(tp.MODULES) + len(tp.DOCS)
    assert COMMIT in inspect
    doc = staging_receipt.guidance('Find "recover" in TECHNICAL.md')
    assert "first_offsets" in doc and "source" in doc and "TECHNICAL.md" in doc
    assert 'page unavailable' in staging_receipt.guidance('TECHNICAL.md page 99')
    assert "Integrity unknown" in tp.guidance("Inspect SPEC.md", {"commit": "d"*40})
    (installed / "SPEC.md").unlink()
    assert "SPEC.md missing" in staging_receipt.guidance("Inspect SPEC.md")
    (installed / "SPEC.md").write_text("UNREVIEWED")
    msg = staging_receipt.guidance("Inspect SPEC.md")
    assert "UNREVIEWED" not in msg and "mismatch" in msg
    (tp.ROOT / tp.MODULES[0]).write_text("UNREVIEWED")
    assert tp.MODULES[0] + " mismatch" in staging_receipt.guidance("Inspect the deployment")
    monkeypatch.setenv("MINIMOI_ENV", "production")
    assert tp.guidance("Inspect the release files", {"commit": COMMIT}) == ""


def test_three_pages_search_and_change(dev, tmp_path):
    path = tmp_path / "sample.py"
    text = "ü=1\n"*500 + "middle\n" + "a=3\n"*500 + "# end"
    path.write_text(text)
    args = dict(path=str(path), limit=2000)
    found = []
    for index in range(3):
        out = H.run(dict(operation="read", arguments=args, expires_at=time.time()+10,
                         denied_paths=[], forbidden_values=[]))
        assert out["status"] == "done", out
        assert host_files.valid_output(out, "minimoi_host_read", args)
        evidence = tp.page_evidence('find "middle"', out["data"])
        found.append(out["data"]["text"])
        assert evidence["first_offsets"] == ([2000] if index == 1 else [])
        assert evidence["coverage"] == "partial" and evidence["start"] == index*2000
        args.update(evidence.get("continue_with", {}))
    assert "".join(found) == text
    assert "continue_with" not in evidence
    path.write_text("changed")
    assert H.run(dict(operation="read", arguments=args, expires_at=time.time()+10,
                      denied_paths=[], forbidden_values=[]))["code"] == "host_source_changed"


@pytest.fixture
def mc(dev, rig, tmp_path, monkeypatch):
    from core.minimoi_actions import receipts
    monkeypatch.setattr(receipts, "_cursor", lambda conn: MagicMock())
    rig.svc.bindings._by_hash = {
        k: replace(b, work_artifacts=frozenset({"read", "save"})) if b.seat=="mc" else b
        for k, b in rig.svc.bindings._by_hash.items()}
    rig.adapter.client = TaskClient("http://tasks:8772", "tok-mc",
                                    session=Session(create_app(rig.svc, work_artifacts_root=tmp_path/"private-work")))
    binding = rig.host._bind(None, None)
    binding.ledger_id, binding.generation = 1, 1
    monkeypatch.setattr(rig.host, "_bind", lambda *a: binding)
    return rig


def save(mc, **updates):
    args = dict(title="Design", content="Alpha.\nBravo.", expected_revision=0, unresolved=[])
    args.update(updates)
    return mc.adapter.work_save(mc.host, args, caller())


def test_real_work_save_compare_stale(mc):
    saved = save(mc)
    assert saved["status"] == "done", saved
    doc = saved["data"]["artifact"]
    aid = doc["artifact_id"]
    assert doc["inspection"]["exact_fields"]
    assert doc["inspection"]["text_sha256"] == tp.sha(b"Alpha.\nBravo.")
    assert doc["inspection"]["text_sha256"] != doc["inspection"]["record_sha256"]
    second = save(mc, artifact_id=aid, expected_revision=1, content="Alpha.\nCharlie.")
    assert second["status"] == "done", second
    stale = save(mc, artifact_id=aid, expected_revision=1, content="Stale.")
    assert stale["status"] == "refused", stale
    mc.host.note = "Compare revisions 1 and 2 of " + aid
    answer = mc.adapter.work_read(mc.host, dict(action="read", artifact_id=aid, revision=1), caller())
    assert answer["data"]["comparison"]["first_text_difference"] == 7
    assert answer["data"]["comparison"]["second"]["revision"] == 2
    mc.host.note = "Compare revisions 1 and 3 of " + aid
    answer = mc.adapter.work_read(mc.host, dict(action="read", artifact_id=aid, revision=1), caller())
    assert answer["data"]["comparison"]["status"] == "revision_unavailable"


def test_lost_ack_and_recover_read_only(mc, monkeypatch):
    original = mc.adapter.client.work_artifacts
    writes = []

    def lose(action, args, **kwargs):
        data = original(action, args, **kwargs)
        if action == "save":
            writes.append(data["artifact_id"])
            raise TaskServiceUnavailable("simulated lost acknowledgement")
        return data
    monkeypatch.setattr(mc.adapter.client, "work_artifacts", lose)
    result = save(mc)
    assert result["status"] == "unknown"
    discovered = mc.adapter.work_read(mc.host, dict(action="find", query="Design"), caller())
    [item] = discovered["data"]["items"]
    recovered = mc.adapter.work_read(mc.host, dict(action="read", artifact_id=item["artifact_id"], revision=1), caller())
    assert writes == [item["artifact_id"]]
    assert recovered["data"]["inspection"]["text_sha256"] == tp.sha(b"Alpha.\nBravo.")
    assert recovered["data"]["source_turn"].startswith("mc-floor:")


def test_mismatched_readback_keeps_unknown(mc, monkeypatch):
    original = mc.adapter.client.work_artifacts

    def corrupt(*a, **kw):
        return dict(original(*a, **kw), content="another draft", redactions=1)
    monkeypatch.setattr(mc.adapter.client, "work_artifacts", corrupt)
    answer = save(mc)
    assert answer["status"] == "unknown", answer
    assert "another draft" not in json.dumps(answer)
    assert all(r["state"] == "unknown" for r in mc.receipts.rows.values())


def test_host_callback_requires_admission_and_offers_continuation(dev, monkeypatch):
    from contextlib import nullcontext
    digest = tp.sha(b"a" * 3000)
    out = dict(status="done", code="host_read", data=dict(hash_kind="source_bytes", sha256=digest,
               source_bytes=3000, total=3000, text="a"*2000, offset=0, view="utf8_text", next_offset=2000))
    args = dict(path="/bounded.py")
    service = SimpleNamespace(_tx=nullcontext, _bind=lambda *a: SimpleNamespace(ledger_id=1, generation=1),
                              _owner_words=lambda b: ('find "aaaa"', None))
    who = SimpleNamespace(tool="minimoi_host_read", offered_tools=["minimoi_host_read"],
                          tool_call_id="id", instance_id="test", policy_version="v")
    token = "f"*64
    callback = dict(operation_id="f"*36, result=out, nonce=token)
    cursor = MagicMock()
    cursor.fetchone.return_value = dict(nonce_sha256=tp.sha(token.encode()), request_sha256=host_files.digest(args),
                                        result_sha256=None)
    monkeypatch.setattr(host_files, "_cursor", lambda conn: nullcontext(cursor))
    before = host_files.complete(service, args, who, dict(callback, nonce="3"*64))
    assert before["status"] == "refused" and "continue_with" not in before["message"]
    result = host_files.complete(service, args, who, callback)
    assert '"offset": 2000' in result["message"] and '"match_count": 500' in result["message"]
    assert result["data"] == out["data"]
    monkeypatch.setenv("MINIMOI_ENV", "production")
    assert "continue_with" not in host_files.complete(service, args, who, callback)["message"]


def test_comparison_does_not_follow_other_documents(mc, monkeypatch):
    saved = save(mc)["data"]["artifact"]
    before = mc.adapter.client.work_artifacts
    calls = []

    def count(action, args, **kw):
        calls.append(args)
        return before(action, args, **kw)
    monkeypatch.setattr(mc.adapter.client, "work_artifacts", count)
    mc.host.note = "Compare revisions 1 and 2 of wa-" + "2"*32
    first = dict(artifact_id=saved["artifact_id"], revision=1)
    answer = mc.adapter.work_read(mc.host, dict(action="read", **first), caller())
    assert "comparison" not in answer["data"]
    assert calls == [first]


def test_hide_invalid_work_revision(mc, monkeypatch):
    saved = save(mc)["data"]["artifact"]
    original = mc.adapter.client.work_artifacts

    def corrupted(*args, **kwargs):
        return dict(original(*args, **kwargs), revision=4)
    monkeypatch.setattr(mc.adapter.client, "work_artifacts", corrupted)
    answer = mc.adapter.work_read(mc.host, dict(action="read", artifact_id=saved["artifact_id"], revision=1), caller())
    assert answer["status"] == "unknown" and saved["content"] not in answer["message"] and not answer["data"]


def test_document_pages_and_subject_guard(installed):
    raw = ("ü" * 1800 + "middle"*300 + "END").encode()
    for page, expected in [("first", "ü"), ("middle", "middle"), ("last", "END")]:
        answer = tp.document("SPEC.md page " + page, "SPEC.md", raw)
        assert answer.splitlines()[-1].startswith(expected)
    assert staging_receipt.guidance("Good morning") == ""
