"""The five boundary properties revision 7 makes mechanical.

Each test here reproduces one concrete way the committed implementation could
be made to lie: a short write reported as a durable commit, a validated grant
or receipt changed after validation, one single-use grant spent twice, a
malformed request escaping the response envelope, and a stored control record
trusted because of where it was found rather than what it says.

Nothing is simulated. The short-write tests drive the real writer through the
same seam the crash tests use, the concurrency test races two real threads
through the real issuer, and the control-record tests corrupt real files in a
real work tree and then ask the service an ordinary question about them.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from types import MappingProxyType

import pytest

from work_support import Crash
from domains.cos.work import control, grants, service, store
from domains.cos.work.envelope import (
    Receipt,
    WorkError,
    make_receipt,
    new_operation_id,
    success_response,
)


def paths_for(flow, work_id):
    return store.WorkPaths(directory=flow.work_dir(work_id))


def code_of(response):
    assert response["ok"] is False, response
    return response["error"]["code"]


def make_receipt_over(operation_id, effect, outcome, backing):
    """A receipt whose fields are given as a read-only view of ``backing``."""
    return Receipt(
        operation_id=operation_id,
        effect=effect,
        outcome=outcome,
        fields=MappingProxyType(backing),
    )


@pytest.fixture
def short_writes(monkeypatch):
    """Force the partial writes ``os.write`` is allowed to make.

    ``install()`` truncates every raw write to one byte for the whole call;
    ``install(arm_at=..., disarm_at=...)`` truncates only between two named
    transaction steps, so one site can be singled out. ``progress=0`` makes
    every write report no progress at all.
    """
    real = store._raw_write

    def install(*, arm_at=None, disarm_at=None, progress=1):
        state = {"armed": arm_at is None, "short": 0}

        def raw(handle, view):
            if state["armed"] and len(view) > progress:
                state["short"] += 1
                if progress == 0:
                    return 0
                return real(handle, view[:progress])
            return real(handle, view)

        monkeypatch.setattr(store, "_raw_write", raw)

        if arm_at is not None:
            def hook(step):
                if step == arm_at:
                    state["armed"] = True
                elif disarm_at is not None and step == disarm_at:
                    state["armed"] = False

            monkeypatch.setattr(store, "_checkpoint", hook)
        return state

    return install


# -- B1: a short write may never be reported as a durable commit -----------


def test_short_write_publishes_the_whole_canonical_payload(workspace, short_writes):
    """one-byte writes still produce the exact bytes the name promises"""
    state = short_writes()
    payload = store.encode_json({"schema_version": 1, "note": "x" * 400})
    operation_id = new_operation_id()

    store.publish(workspace, "control.json", payload, operation_id=operation_id)

    assert state["short"] > 1
    assert (workspace / "control.json").read_bytes() == payload


def test_short_write_installs_a_complete_record_candidate(flow, short_writes):
    """a truncated work.json can never be installed and then confirmed"""
    work_id = flow.started()
    paths = paths_for(flow, work_id)
    state = short_writes(arm_at="P6", disarm_at="P7")

    response = flow.write(work_id, "A complete draft, written one byte at a time.\n")

    assert response["ok"] is True, response["error"]
    assert state["short"] > 1
    record, document, snap = store.read_record(paths)
    assert [artifact.ref for artifact in record.artifacts] == ["art-0001"]
    assert snap.raw == store.encode_json(document)


def test_short_write_publishes_the_whole_content_output(flow, short_writes):
    """the digest a record pins is the digest of what actually landed"""
    work_id = flow.started()
    paths = paths_for(flow, work_id)
    content = "A draft long enough that one byte is not all of it.\n" * 20
    state = short_writes(arm_at="P7", disarm_at="P8")

    response = flow.write(work_id, content)

    assert response["ok"] is True, response["error"]
    assert state["short"] > 1
    record = store.read_record(paths)[0]
    artifact = record.artifacts[0]
    published = paths.directory / artifact.path
    assert published.read_text(encoding="utf-8") == content
    assert hashlib.sha256(published.read_bytes()).hexdigest() == artifact.sha256


def test_a_write_that_never_progresses_reaches_no_committed_marker(flow, short_writes):
    """a stalled write fails; it does not commit what it did not write"""
    work_id = flow.started()
    paths = paths_for(flow, work_id)
    before = store.read_record(paths)[2].sha256
    operation_id = new_operation_id()
    short_writes(arm_at="P7", disarm_at="P8", progress=0)

    with pytest.raises(OSError):
        flow.write(work_id, "A draft that cannot be written.\n", operation_id=operation_id)

    assert store.read_terminal(paths, operation_id) is None
    assert store.read_record(paths)[2].sha256 == before
    assert store.read_record(paths)[0].artifacts == ()


# -- B2: validated authority and receipts cannot change afterwards ---------


def test_a_minted_grant_cannot_have_its_provenance_changed(issuer, flow):
    """mint-time policy is the last word on what these bytes are"""
    content = "Text an external turn captured.\n"
    grant = issuer.mint(
        effect="attach_source",
        subject="career",
        conversation_id="owner",
        data_class="external_public",
        source_class="external_source",
        work_id=flow.started(),
        content_sha256=flow._sha(content),
        content_bytes=len(content.encode("utf-8")),
    )

    with pytest.raises(TypeError):
        grant.bindings["source_class"] = "robert_source"

    assert grant.source_class == "external_source"
    assert issuer.peek(grant.grant_ref).source_class == "external_source"


def test_a_grant_binding_set_cannot_gain_a_resource(issuer, flow):
    """the authority cannot be widened to a second resource after mint"""
    grant = issuer.mint(
        effect="open_work", subject="career", work_id=flow.started()
    )

    with pytest.raises(TypeError):
        grant.bindings["allow_create"] = True

    assert grant.allow_create is False


def test_a_receipt_allowlist_cannot_change_after_construction():
    """a validated receipt cannot gain a body-carrying key afterwards"""
    operation_id = new_operation_id()
    receipt = make_receipt(
        operation_id, "search_sources", "ok", subject="career", result_count=0
    )

    with pytest.raises(TypeError):
        receipt.fields["relative_path"] = "sources/0001-leak.md"

    envelope = success_response("search_sources", operation_id, {}, receipt)
    assert set(envelope["receipt"]) == {
        "operation_id",
        "effect",
        "outcome",
        "subject",
        "result_count",
    }


# -- B3: one grant is one use, whatever the interleaving ------------------


def test_a_grant_cannot_be_spent_twice(issuer, flow):
    """spending an entry that is no longer live is refused, not ignored"""
    grant = issuer.mint(effect="open_work", subject="career", work_id=flow.started())
    issuer.consume(grant)

    with pytest.raises(WorkError) as excinfo:
        issuer.consume(grant)
    assert excinfo.value.code == "grant_invalid"


def test_two_threads_cannot_both_use_one_grant(issuer, flow):
    """verification and consumption are one step, so exactly one use wins"""
    work_id = flow.started()
    rounds = 25
    accepted: list[str] = []
    refused: list[str] = []
    guard = threading.Lock()

    for _ in range(rounds):
        grant = issuer.mint(effect="open_work", subject="career", work_id=work_id)
        barrier = threading.Barrier(2)

        def use():
            barrier.wait()
            try:
                issuer.verify_and_consume(
                    grant.grant_ref,
                    effect="open_work",
                    subject="career",
                    resolved={"work_id": work_id},
                )
            except WorkError as exc:
                with guard:
                    refused.append(exc.code)
            else:
                with guard:
                    accepted.append(grant.grant_ref)

        threads = [threading.Thread(target=use) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    assert len(accepted) == rounds
    assert len(refused) == rounds
    assert set(refused) == {"grant_invalid"}


# -- B4: a malformed request answers inside the envelope ------------------


@pytest.mark.parametrize(
    "root_refs",
    [
        123,
        {"root_ref": "resumes"},
        [["resumes"]],
        [{"root_ref": "resumes"}],
        ["../outside"],
        ["Resumes"],
        [None],
        [],
    ],
    ids=[
        "scalar",
        "object",
        "unhashable-member",
        "object-member",
        "traversal",
        "not-an-identifier",
        "null-member",
        "empty",
    ],
)
def test_malformed_root_refs_answer_inside_the_envelope(
    flow, work_root, snapshot_tree, root_refs
):
    """no request shape escapes as a raw exception, and none writes anything"""
    work_id = flow.started()
    available = list(flow.service.accumulation.available_root_refs("career"))
    grant = flow.mint("search_sources", work_id=work_id, root_refs=available)
    before = snapshot_tree(work_root)

    response = flow.call(
        "search_sources",
        {"work_id": work_id, "query": "operations", "root_refs": root_refs},
        grant=grant,
    )

    assert response["work_contract_version"] == 1
    assert response["effect"] == "search_sources"
    assert code_of(response) == "invalid_request"
    assert snapshot_tree(work_root) == before


# -- B5: stored control records are exact bound schemas -------------------


def crashed_pending(flow, work_id, crash_at, uninjected, *, content="A draft.\n"):
    operation_id = new_operation_id()
    crash_at("P6")
    with pytest.raises(Crash):
        flow.write(work_id, content, operation_id=operation_id)
    uninjected()
    paths = paths_for(flow, work_id)
    path = paths.pending / f"{operation_id}.json"
    return operation_id, paths, path, json.loads(path.read_bytes())


def rewrite(path, document):
    """Replace an immutable control record with a corrupted one."""
    path.unlink()
    if isinstance(document, bytes):
        path.write_bytes(document)
    else:
        path.write_bytes(store.encode_json(document))
    os.chmod(path, 0o600)


def test_a_real_pending_object_round_trips(flow, crash_at, uninjected):
    """the exact parser accepts exactly what the service writes"""
    work_id = flow.started()
    _, _, _, document = crashed_pending(flow, work_id, crash_at, uninjected)
    assert store.parse_intent(document).as_document() == document


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda d: d.update(note="a body"), "unknown-field"),
        (lambda d: d.update(operation_id="not-a-uuid"), "identifier"),
        (lambda d: d.update(record_candidate_sha256="00"), "digest"),
        (lambda d: d.update(target_relative_path="../../escape.md"), "traversal"),
        (lambda d: d.update(target_relative_path="sources/0001-letter.md"), "wrong-subtree"),
        (lambda d: d.update(effect="search_sources"), "effect-mismatch"),
        (lambda d: d.update(context_class="robert_source"), "provenance"),
        (lambda d: d.update(created_at="whenever"), "timestamp"),
        (lambda d: d.update(subject="Career/../other"), "subject"),
        (lambda d: d.update(ref="src-0001"), "ref-kind"),
        (lambda d: d.pop("record_sha256_before"), "missing-field"),
        (lambda d: d.pop("output_sha256"), "half-a-group"),
        (lambda d: d["receipt"].update(operation_id=new_operation_id()), "receipt-identity"),
        (lambda d: d["receipt"].update(work_id=new_operation_id()), "receipt-cross-field"),
    ],
)
def test_parse_intent_refuses_a_malformed_pending_object(
    flow, crash_at, uninjected, mutate, reason
):
    """every field of the pending object is validated, not stringified"""
    work_id = flow.started()
    _, _, _, document = crashed_pending(flow, work_id, crash_at, uninjected)
    mutate(document)

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_invalid_json():
    """a corrupted control record is not readable, not merely unusual"""
    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(store.decode_control(b"{not json", "an operation record"))
    assert excinfo.value.code == "invalid_request"


@pytest.mark.parametrize(
    "document,reason",
    [
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "committed",
          "request_sha256": "a" * 64}, "committed-without-receipt"),
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "finished",
          "request_sha256": "a" * 64}, "unknown-outcome"),
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "abandoned",
          "request_sha256": "a" * 64, "note": "a body"}, "unknown-field"),
        ({"schema_version": 1, "operation_id": "not-a-uuid", "outcome": "abandoned",
          "request_sha256": "a" * 64}, "identifier"),
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "abandoned",
          "request_sha256": "short"}, "digest"),
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "quarantined",
          "request_sha256": "a" * 64, "reason_code": "because",
          "relative_path": "work.json"}, "unknown-reason"),
        ({"schema_version": 1, "operation_id": new_operation_id(), "outcome": "quarantined",
          "request_sha256": "a" * 64, "reason_code": "unreferenced_output",
          "relative_path": "../../etc/passwd"}, "traversal"),
        ({"schema_version": 2, "operation_id": new_operation_id(), "outcome": "abandoned",
          "request_sha256": "a" * 64}, "schema-version"),
    ],
)
def test_parse_terminal_refuses_a_malformed_marker(document, reason):
    """the terminal marker is an exact schema with conditional groups"""
    with pytest.raises(WorkError) as excinfo:
        store.parse_terminal(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_terminal_refuses_a_receipt_for_another_operation():
    """a marker may not answer with a receipt that is not about it"""
    document = {
        "schema_version": 1,
        "operation_id": new_operation_id(),
        "outcome": "committed",
        "request_sha256": "a" * 64,
        "receipt": make_receipt(
            new_operation_id(), "search_sources", "ok", subject="career", result_count=1
        ).as_dict(),
    }
    with pytest.raises(WorkError) as excinfo:
        store.parse_terminal(document)
    assert excinfo.value.code == "invalid_request"


def reservation_document(flow, operation_id):
    subject_paths = flow.service.store.subject_paths(flow.subject)
    path = subject_paths.creates / f"{operation_id}.json"
    return subject_paths, path, json.loads(path.read_bytes())


def test_a_real_reservation_round_trips(flow):
    """the exact parser accepts exactly what a create writes"""
    operation_id = flow.new_operation_id()
    response = flow.create(operation_id=operation_id)
    assert response["ok"] is True
    _, _, document = reservation_document(flow, operation_id)
    assert store.parse_reservation(document).as_document() == document


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda d: d.update(note="a body"), "unknown-field"),
        (lambda d: d.update(work_dirname="../escape"), "directory"),
        (lambda d: d.update(work_dirname="operations-lead--" + new_operation_id()), "work-id"),
        (lambda d: d.update(work_id="not-a-uuid"), "identifier"),
        (lambda d: d.update(record_candidate_sha256="nope"), "digest"),
        (lambda d: d.update(reserved_at="whenever"), "timestamp"),
        (lambda d: d.update(record_sha256_before="b" * 64), "impossible-precondition"),
        (lambda d: d["receipt"].update(subject="decision-memo"), "receipt-cross-field"),
        (lambda d: d.pop("receipt"), "missing-receipt"),
    ],
)
def test_parse_reservation_refuses_a_malformed_record(flow, mutate, reason):
    """a create's recovery point is validated before it becomes a path"""
    operation_id = flow.new_operation_id()
    assert flow.create(operation_id=operation_id)["ok"] is True
    _, _, document = reservation_document(flow, operation_id)
    mutate(document)

    with pytest.raises(WorkError) as excinfo:
        store.parse_reservation(document)
    assert excinfo.value.code == "invalid_request"


# -- B5, end to end: recovery refuses to act on an unvalidated record ------


def test_a_corrupted_pending_object_answers_closed_and_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """a retry over a malformed intent installs nothing and reports nothing"""
    work_id = flow.started()
    operation_id, paths, path, _ = crashed_pending(flow, work_id, crash_at, uninjected)
    rewrite(path, b"{ this is not the record we wrote")
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert response["work_contract_version"] == 1
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


def test_a_pending_object_with_a_foreign_receipt_answers_closed(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """a receipt about other work cannot become this operation's answer"""
    work_id = flow.started()
    operation_id, paths, path, document = crashed_pending(
        flow, work_id, crash_at, uninjected
    )
    document["receipt"]["operation_id"] = new_operation_id()
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


def test_a_pending_object_naming_a_path_outside_the_work_item_answers_closed(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """no path is cleaned or published from an unvalidated relative path"""
    work_id = flow.started()
    operation_id, paths, path, document = crashed_pending(
        flow, work_id, crash_at, uninjected
    )
    document["target_relative_path"] = "../../../../tmp/escape.md"
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


def test_a_corrupted_terminal_marker_answers_closed(
    flow, work_root, snapshot_tree
):
    """a duplicate answer comes from a validated marker or from none"""
    work_id = flow.started()
    operation_id = new_operation_id()
    content = "A committed draft.\n"
    assert flow.write(work_id, content, operation_id=operation_id)["ok"] is True
    paths = paths_for(flow, work_id)
    marker = paths.directory / paths.terminal_relative(operation_id)
    document = json.loads(marker.read_bytes())
    document["receipt"]["relative_path"] = "../../elsewhere.md"
    rewrite(marker, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, content, operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert snapshot_tree(work_root) == before


def test_a_corrupted_create_reservation_answers_closed(
    flow, work_root, snapshot_tree
):
    """a create retry validates the record that owns its operation id"""
    operation_id = flow.new_operation_id()
    assert flow.create(operation_id=operation_id)["ok"] is True
    subject_paths, path, _ = reservation_document(flow, operation_id)
    rewrite(path, b"{ not a reservation")
    before = snapshot_tree(work_root)

    response = flow.create(operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert snapshot_tree(work_root) == before


def test_a_reservation_naming_another_directory_answers_closed(
    flow, work_root, snapshot_tree
):
    """the directory a retry completes comes from a validated name"""
    operation_id = flow.new_operation_id()
    assert flow.create(operation_id=operation_id)["ok"] is True
    subject_paths, path, document = reservation_document(flow, operation_id)
    document["work_dirname"] = "../../escape"
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.create(operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert snapshot_tree(work_root) == before


def test_no_leaked_exception_types_from_control_records():
    """the boundary answers with Work errors, not decoder internals"""
    for call in (
        lambda: store.parse_intent(b"not a mapping"),
        lambda: store.parse_terminal([1, 2, 3]),
        lambda: store.parse_reservation(None),
        lambda: store.decode_control(b"\xff\xfe", "a terminal marker"),
    ):
        with pytest.raises(WorkError):
            call()


def test_control_record_failure_is_a_closed_work_error():
    """the failure class is a Work error carrying the closed code"""
    assert issubclass(store.ControlRecordInvalid, WorkError)
    assert store.ControlRecordInvalid("x").code == "invalid_request"


# =========================================================================
# Revision 8 — the four boundary defects Codex proved against revision 7.
#
# B6: an immutable wrapper is not immutable if someone still holds the dict
# behind it. B7: the pending parser accepted shapes the writer never emits,
# and one of them mutated canonical state before failing. B8: a receipt and
# the record carrying it were only partly cross-checked. B9: the
# create-occupancy path wrote a marker its own parser refuses.
# =========================================================================


# -- B6: a validated object owns its own copy of every mapping ------------


def test_a_receipt_over_a_mapping_proxy_cannot_be_changed_afterwards():
    """a read-only view of someone else's dict is not immutability"""
    backing = {"subject": "career", "work_id": new_operation_id(), "state": "continuing"}
    receipt = make_receipt_over(new_operation_id(), "open_work", "ok", backing)

    backing["subject"] = "tampered"

    assert receipt.fields["subject"] == "career"
    assert receipt.as_dict()["subject"] == "career"


def test_a_receipt_over_a_mapping_proxy_cannot_gain_a_forbidden_key():
    """the allowlist cannot be defeated by writing behind the proxy"""
    backing = {"subject": "career", "result_count": 0}
    receipt = make_receipt_over(new_operation_id(), "search_sources", "ok", backing)

    backing["relative_path"] = "sources/0001-leak.md"

    assert "relative_path" not in receipt.fields
    assert "relative_path" not in receipt.as_dict()
    assert set(receipt.as_dict()) == {
        "operation_id",
        "effect",
        "outcome",
        "subject",
        "result_count",
    }


def test_a_grant_built_over_a_mapping_proxy_keeps_its_own_bindings():
    """a directly constructed grant copies the authority it was given"""
    from datetime import datetime, timedelta, timezone
    from types import MappingProxyType

    from domains.cos.work.grants import Grant

    backing = {"work_id": new_operation_id(), "source_class": "external_source"}
    issued = datetime.now(timezone.utc)
    grant = Grant(
        grant_ref="grant-1",
        turn_id="turn-1",
        effect="attach_source",
        subject="career",
        data_class="external_public",
        egress="none",
        issued_at=issued,
        expires_at=issued + timedelta(minutes=1),
        conversation_id="owner",
        bindings=MappingProxyType(backing),
    )

    backing["source_class"] = "robert_source"
    backing["allow_create"] = True

    assert grant.source_class == "external_source"
    assert grant.allow_create is False
    assert "allow_create" not in grant.bindings


def test_a_nested_mapping_behind_a_proxy_is_copied_too():
    """the copy is recursive, so no nested alias survives either"""
    from types import MappingProxyType

    from domains.cos.work.envelope import freeze

    inner = {"ref": "art-0001"}
    frozen = freeze(MappingProxyType({"pinned": MappingProxyType(inner)}))

    inner["ref"] = "art-9999"

    assert frozen["pinned"]["ref"] == "art-0001"


# -- B7: a pending object is exactly the shape this writer emits ----------


def content_pending(flow, work_id, crash_at, uninjected, *, content="A draft.\n"):
    """A crashed write whose record candidate is staged and matching."""
    operation_id = new_operation_id()
    crash_at("P7")
    with pytest.raises(Crash):
        flow.write(work_id, content, operation_id=operation_id)
    uninjected()
    paths = paths_for(flow, work_id)
    path = paths.pending / f"{operation_id}.json"
    return operation_id, paths, path, json.loads(path.read_bytes())


def test_parse_intent_requires_the_content_group_for_a_content_effect(
    flow, crash_at, uninjected
):
    """a write_artifact record without its content fields is not a shape we write"""
    work_id = flow.started()
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    for key in store._INTENT_CONTENT_GROUP:
        document.pop(key)

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_requires_the_embedded_receipt(flow, crash_at, uninjected):
    """recovery commits forward from the receipt, so it is never optional"""
    work_id = flow.started()
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    document.pop("receipt")

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_a_pending_object_without_its_content_group_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """a metadata-only reading of a content write may not install a candidate"""
    work_id = flow.started()
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    for key in store._INTENT_CONTENT_GROUP:
        document.pop(key)
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


def test_a_pending_object_without_a_receipt_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """no terminal is published from a record that carries no receipt"""
    work_id = flow.started()
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    document.pop("receipt")
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


# -- B8: a receipt and its record state the same thing about the same bytes


@pytest.mark.parametrize(
    "key,value",
    [
        ("revision", 99),
        ("bytes", 8),
        ("context_class", "coauthored_output"),
        ("created_at", "2001-01-01T00:00:00Z"),
    ],
)
def test_parse_intent_refuses_a_receipt_that_disagrees_about_a_shared_field(
    flow, crash_at, uninjected, key, value
):
    """every value both records state must be the same value"""
    work_id = flow.started()
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    assert document["receipt"][key] != value
    document["receipt"][key] = value

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_an_edit_receipt_that_supersedes_something_else(
    flow, crash_at, uninjected
):
    """the reference an edit replaces is part of that identity too"""
    work_id = flow.started()
    written = flow.write(work_id, "A first draft.\n")
    ref = written["result"]["artifact_ref"]
    digest = written["result"]["sha256"]

    operation_id = new_operation_id()
    crash_at("P7")
    with pytest.raises(Crash):
        flow.edit_inline(
            work_id, "In my own words.\n", ref, digest, operation_id=operation_id
        )
    uninjected()
    paths = paths_for(flow, work_id)
    document = json.loads((paths.pending / f"{operation_id}.json").read_bytes())

    assert store.parse_intent(document).as_document() == document
    document["receipt"]["supersedes_ref"] = "art-9999"

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_a_receipt_that_disagrees_about_provenance_never_becomes_the_answer(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """a mismatched receipt is refused before recovery can return it"""
    work_id = flow.started()
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    document["receipt"]["context_class"] = "coauthored_output"
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = flow.write(work_id, "A draft.\n", operation_id=operation_id)

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


# -- B9: every control record this service writes is one it can read ------


def occupied_tree(flow, crash_at, uninjected, *, intruder="intruder.md"):
    """Leave a reservation-owned directory holding something we never wrote."""
    operation_id = new_operation_id()
    crash_at("create:mkdir:operations/staging")
    with pytest.raises(Crash):
        flow.create(label="An occupied item", operation_id=operation_id)
    uninjected()

    subject_paths = flow.service.store.subject_paths(flow.subject)
    reservation = json.loads(
        (subject_paths.creates / f"{operation_id}.json").read_bytes()
    )
    directory = subject_paths.work_base / reservation["work_dirname"]
    planted = directory / intruder
    planted.write_text("Something this create never wrote.\n", "utf-8")
    os.chmod(planted, 0o600)
    return operation_id, store.WorkPaths(directory=directory)


def test_the_create_occupancy_marker_round_trips_through_its_parser(
    flow, crash_at, uninjected
):
    """the marker the occupied path writes is one read_terminal can read"""
    operation_id, paths = occupied_tree(flow, crash_at, uninjected)

    response = flow.create(label="An occupied item", operation_id=operation_id)

    assert code_of(response) == "stale_context"
    terminal = store.read_terminal(paths, operation_id)
    assert terminal is not None
    assert terminal.outcome == "quarantined"
    assert terminal.reason_code == "create_path_occupied"
    assert terminal.relative_path == "intruder.md"
    document = json.loads(
        (paths.directory / paths.terminal_relative(operation_id)).read_bytes()
    )
    assert store.parse_terminal(document).as_document() == document


def test_a_second_retry_over_an_occupied_tree_answers_the_same_way(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """the marker written by the first retry is what the second one reads"""
    operation_id, paths = occupied_tree(flow, crash_at, uninjected)

    first = flow.create(label="An occupied item", operation_id=operation_id)
    after_first = snapshot_tree(work_root)
    second = flow.create(label="An occupied item", operation_id=operation_id)

    assert code_of(first) == "stale_context"
    assert code_of(second) == "stale_context"
    assert first["error"] == second["error"]
    assert snapshot_tree(work_root) == after_first


def parse_control_record(path, relative):
    """Read one stored control record through the exact parser that owns it."""
    document = json.loads(path.read_bytes())
    parts = relative.split("/")
    if parts[0] == store.CREATES_DIRNAME:
        return store.parse_reservation(document)
    if parts[-2] == store.PENDING_DIRNAME:
        return store.parse_intent(document)
    if path.name.endswith(".terminal.json"):
        return store.parse_terminal(document)
    return None


def test_every_control_record_the_service_writes_round_trips(
    flow, crash_at, uninjected, work_root
):
    """no write site can produce a record its own parser refuses"""
    work_id = flow.started(label="A busy item")
    written = flow.write(work_id, "A first draft.\n")
    ref = written["result"]["artifact_ref"]
    digest = written["result"]["sha256"]
    flow.attach_inline(work_id, "Text an external turn captured.\n")
    edited = flow.edit_inline(work_id, "In my own words.\n", ref, digest)
    proposed = flow.propose(
        work_id, "approved_text", edited["result"]["artifact_ref"]
    )
    flow.decide(work_id, proposed["result"]["pending_id"], "approved_text")

    approved_dir = flow.work_dir(work_id).name
    qualified = (
        f"approved:{flow.subject}/{approved_dir}/{edited['result']['relative_path']}"
    )
    citing = flow.started(label="A citing item")
    cited = flow.write(
        citing,
        "A draft that cites it.\n",
        based_on=[{"ref": qualified, "sha256": edited["result"]["sha256"]}],
    )
    assert cited["ok"] is True

    # A crashed write leaves a real pending object behind, and an occupied
    # create leaves the quarantine marker that path publishes.
    crash_at("P7")
    with pytest.raises(Crash):
        flow.write(citing, "A draft that never landed.\n")
    uninjected()
    occupied_id, _ = occupied_tree(flow, crash_at, uninjected)
    assert code_of(flow.create(label="An occupied item", operation_id=occupied_id)) == (
        "stale_context"
    )

    seen = 0
    for directory, _dirnames, filenames in os.walk(work_root):
        for name in filenames:
            if not name.endswith(".json"):
                continue
            path = Path(directory) / name
            relative = str(path.relative_to(work_root))
            if "/conversations/" in f"/{relative}" or name == store.WORK_RECORD_FILENAME:
                continue
            parsed = parse_control_record(path, relative)
            if parsed is None:
                continue
            assert parsed.as_document() == json.loads(path.read_bytes()), relative
            seen += 1
    assert seen >= 4


# -- B10: a pending object is one of a closed set of per-effect variants ---


def crashed_pending_for(flow, crash_at, uninjected, run, *, work_id=None, step="P7"):
    """Drive one real write to a crash point and read its pending object.

    ``step`` is ``P7`` for the three effects that publish bytes of their own
    and ``P10`` for the three that do not, because that is where each one is
    interrupted with its pending object already published.
    """
    operation_id = new_operation_id()
    crash_at(step)
    with pytest.raises(Crash):
        run(operation_id)
    uninjected()
    if work_id is None:
        subject_paths = flow.service.store.subject_paths(flow.subject)
        reservation = json.loads(
            (subject_paths.creates / f"{operation_id}.json").read_bytes()
        )
        paths = store.WorkPaths(
            directory=subject_paths.work_base / reservation["work_dirname"]
        )
    else:
        paths = paths_for(flow, work_id)
    path = paths.pending / f"{operation_id}.json"
    return operation_id, paths, path, json.loads(path.read_bytes())


def open_work_pending(flow, crash_at, uninjected):
    """A real ``open_work`` pending object that writes the conversation pointer."""
    work_id = flow.started(label="An unbound item", conversation_id=None)
    operation_id, paths, path, document = crashed_pending_for(
        flow,
        crash_at,
        uninjected,
        lambda oid: flow.open_existing(work_id, operation_id=oid),
        work_id=work_id,
        step="P10",
    )
    return work_id, operation_id, paths, path, document


def edit_pending(flow, crash_at, uninjected):
    """A real ``use_robert_edit`` pending object, over a draft it supersedes."""
    work_id = flow.started(label="An edited item")
    drafted = flow.write(work_id, "A first draft.\n")
    operation_id, paths, path, document = crashed_pending_for(
        flow,
        crash_at,
        uninjected,
        lambda oid: flow.edit_inline(
            work_id,
            "In my own words.\n",
            drafted["result"]["artifact_ref"],
            drafted["result"]["sha256"],
            operation_id=oid,
        ),
        work_id=work_id,
    )
    return work_id, operation_id, paths, path, document, drafted["result"]


def writer_pending_variants(flow, crash_at, uninjected):
    """Every pending object the six write effects can publish.

    Enumerated from the write sites rather than from the parser: each entry
    is a real crashed operation, so a variant the service genuinely emits
    and the closed table would refuse fails here.
    """
    variants: dict[str, dict] = {}

    def record(name, run, **kwargs):
        _, _, _, document = crashed_pending_for(flow, crash_at, uninjected, run, **kwargs)
        variants[name] = document

    record(
        "open_work/create-binding-the-conversation",
        lambda oid: flow.create(label="A bound item", operation_id=oid),
        step="P10",
    )
    record(
        "open_work/create-without-a-conversation",
        lambda oid: flow.create(
            label="An unbound item", conversation_id=None, operation_id=oid
        ),
        step="P10",
    )

    reopened = flow.started(label="A reopened item", conversation_id=None)
    record(
        "open_work/reopen-writing-the-pointer",
        lambda oid: flow.open_existing(reopened, operation_id=oid),
        work_id=reopened,
        step="P10",
    )

    attaching = flow.started(label="An attaching item")
    record(
        "attach_source",
        lambda oid: flow.attach_inline(
            attaching, "Text an external turn captured.\n", operation_id=oid
        ),
        work_id=attaching,
    )

    drafting = flow.started(label="A drafting item")
    record(
        "write_artifact/without-evidence",
        lambda oid: flow.write(drafting, "A draft.\n", operation_id=oid),
        work_id=drafting,
    )

    # Approved text in one item is the only evidence a ``based_on`` write may
    # pin, so the citing variant needs a whole approved item behind it.
    approved = flow.started(label="An approved item")
    first = flow.write(approved, "A first draft.\n")
    proposed = flow.propose(approved, "approved_text", first["result"]["artifact_ref"])
    flow.decide(approved, proposed["result"]["pending_id"], "approved_text")
    qualified = (
        f"approved:{flow.subject}/{flow.work_dir(approved).name}/"
        f"{first['result']['relative_path']}"
    )
    citing = flow.started(label="A citing item")
    record(
        "write_artifact/pinning-evidence",
        lambda oid: flow.write(
            citing,
            "A draft that cites it.\n",
            based_on=[{"ref": qualified, "sha256": first["result"]["sha256"]}],
            operation_id=oid,
        ),
        work_id=citing,
    )

    editing = flow.started(label="An edited item")
    drafted = flow.write(editing, "A first draft.\n")
    record(
        "use_robert_edit",
        lambda oid: flow.edit_inline(
            editing,
            "In my own words.\n",
            drafted["result"]["artifact_ref"],
            drafted["result"]["sha256"],
            operation_id=oid,
        ),
        work_id=editing,
    )

    deciding = flow.started(label="A deciding item")
    ready = flow.write(deciding, "A draft to decide about.\n")
    record(
        "request_disposition",
        lambda oid: flow.propose(
            deciding, "approved_text", ready["result"]["artifact_ref"], operation_id=oid
        ),
        work_id=deciding,
        step="P10",
    )

    recording = flow.started(label="A recorded item")
    settled = flow.write(recording, "A draft to approve.\n")
    awaiting = flow.propose(
        recording, "approved_text", settled["result"]["artifact_ref"]
    )
    record(
        "record_disposition",
        lambda oid: flow.decide(
            recording,
            awaiting["result"]["pending_id"],
            "approved_text",
            operation_id=oid,
        ),
        work_id=recording,
        step="P10",
    )
    return variants


def test_every_pending_variant_the_writer_emits_round_trips(flow, crash_at, uninjected):
    """the closed table accepts exactly the documents the write sites produce"""
    variants = writer_pending_variants(flow, crash_at, uninjected)

    assert len(variants) == 9
    for name, document in variants.items():
        assert store.parse_intent(document).as_document() == document, name
    assert {document["effect"] for document in variants.values()} == set(
        control.PENDING_VARIANTS
    )


def test_the_variant_table_covers_the_six_write_effects_only(flow):
    """no read effect has a row, so no pending object can name one"""
    from domains.cos.work.envelope import EFFECTS, READ_EFFECTS

    assert set(control.PENDING_VARIANTS) == set(EFFECTS) - set(READ_EFFECTS)


def test_parse_intent_refuses_a_pending_object_for_a_read_effect(
    flow, crash_at, uninjected
):
    """B10.1 — a read publishes a receipt and nothing else, never a pending object"""
    work_id = flow.started()
    operation_id, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    for key in store._INTENT_CONTENT_GROUP:
        document.pop(key)
    document["effect"] = "search_sources"
    document["receipt"] = make_receipt(
        operation_id, "search_sources", "ok", subject=flow.subject, result_count=1
    ).as_dict()

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_a_receipt_that_committed_nothing(
    flow, crash_at, uninjected
):
    """B10.2 — recovery publishes this receipt in a committed terminal"""
    work_id, operation_id, _, _, document = open_work_pending(
        flow, crash_at, uninjected
    )
    document["receipt"] = make_receipt(
        operation_id,
        "open_work",
        "ok",
        subject=flow.subject,
        work_id=work_id,
        state="continuing",
    ).as_dict()

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_a_conversation_binding_on_a_content_write(
    flow, crash_at, uninjected
):
    """B10.3 — the binding group is recovery's authority to install a pointer"""
    _, _, _, _, bound = open_work_pending(flow, crash_at, uninjected)
    drafting = flow.started(label="A drafting item")
    _, _, _, document = content_pending(flow, drafting, crash_at, uninjected)
    for key in store._INTENT_BINDING_GROUP:
        document[key] = bound[key]

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_provenance_the_effect_never_states(
    flow, crash_at, uninjected
):
    """B10.4 — a draft relabelled as co-authored output, agreed by both records"""
    work_id = flow.started()
    _, _, _, draft = content_pending(flow, work_id, crash_at, uninjected)
    draft["context_class"] = "coauthored_output"
    draft["receipt"]["context_class"] = "coauthored_output"

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(draft)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_an_edit_that_claims_to_be_an_agent_draft(
    flow, crash_at, uninjected
):
    """B10.4 — and the reverse relabelling, which the matcher also cannot see"""
    _, _, _, _, document, _drafted = edit_pending(flow, crash_at, uninjected)
    document["context_class"] = "agent_draft"
    document["receipt"]["context_class"] = "agent_draft"

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_requires_an_edit_to_name_what_it_supersedes(
    flow, crash_at, uninjected
):
    """B10.5 — section 6.2 gives supersedes_ref to use_robert_edit always"""
    _, _, _, _, document, _drafted = edit_pending(flow, crash_at, uninjected)
    assert document["receipt"]["supersedes_ref"] == "art-0001"
    document["supersedes_ref"] = None

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_a_draft_that_supersedes_something(
    flow, crash_at, uninjected
):
    """B10.5 — and to use_robert_edit only, so a draft may never carry one"""
    work_id = flow.started()
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    assert "supersedes_ref" not in document["receipt"]
    document["supersedes_ref"] = "art-0001"

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_evidence_an_effect_never_records(
    flow, crash_at, uninjected
):
    """an effect that writes no based_on evidence carries an empty list, not a valid one"""
    _, _, _, _, document, _drafted = edit_pending(flow, crash_at, uninjected)
    assert document["expected_inputs"] == []
    document["expected_inputs"] = [{"ref": "art-0001", "sha256": "a" * 64}]

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_refuses_a_content_write_that_creates_its_record(
    flow, crash_at, uninjected
):
    """only open_work publishes a record that did not exist before"""
    work_id = flow.started()
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    document["record_sha256_before"] = None

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


def test_parse_intent_requires_the_pointer_when_an_open_work_reopens(
    flow, crash_at, uninjected
):
    """a reopen that writes no pointer publishes no pending object at all"""
    _, _, _, _, document = open_work_pending(flow, crash_at, uninjected)
    for key in store._INTENT_BINDING_GROUP:
        document.pop(key)

    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"


# -- B10 end to end: a refused variant leaves the whole tree untouched -----


def refused_variant_changes_nothing(
    flow, work_root, snapshot_tree, paths, path, operation_id, document, retry
):
    """Corrupt one pending object, replay its operation, prove nothing moved."""
    rewrite(path, document)
    before = snapshot_tree(work_root)

    response = retry()

    assert code_of(response) == "invalid_request"
    assert store.read_terminal(paths, operation_id) is None
    assert snapshot_tree(work_root) == before


def test_a_read_effect_pending_object_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """B10.1 end to end"""
    work_id = flow.started()
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    for key in store._INTENT_CONTENT_GROUP:
        document.pop(key)
    document["effect"] = "search_sources"
    document["receipt"] = make_receipt(
        operation_id, "search_sources", "ok", subject=flow.subject, result_count=1
    ).as_dict()

    refused_variant_changes_nothing(
        flow,
        work_root,
        snapshot_tree,
        paths,
        path,
        operation_id,
        document,
        lambda: flow.write(work_id, "A draft.\n", operation_id=operation_id),
    )


def test_a_pending_object_whose_receipt_committed_nothing_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """B10.2 end to end: no binding candidate is installed from an `ok` receipt"""
    work_id, operation_id, paths, path, document = open_work_pending(
        flow, crash_at, uninjected
    )
    document["receipt"] = make_receipt(
        operation_id,
        "open_work",
        "ok",
        subject=flow.subject,
        work_id=work_id,
        state="continuing",
    ).as_dict()

    refused_variant_changes_nothing(
        flow,
        work_root,
        snapshot_tree,
        paths,
        path,
        operation_id,
        document,
        lambda: flow.open_existing(work_id, operation_id=operation_id),
    )


def test_a_foreign_binding_group_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """B10.3 end to end: a content write may not install the conversation pointer"""
    _, _, _, _, bound = open_work_pending(flow, crash_at, uninjected)
    work_id = flow.started(label="A drafting item")
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    for key in store._INTENT_BINDING_GROUP:
        document[key] = bound[key]

    refused_variant_changes_nothing(
        flow,
        work_root,
        snapshot_tree,
        paths,
        path,
        operation_id,
        document,
        lambda: flow.write(work_id, "A draft.\n", operation_id=operation_id),
    )


def test_wrong_fixed_provenance_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """B10.4 end to end: agreement between the two records is not agreement with 6.2"""
    work_id = flow.started()
    operation_id, paths, path, document = content_pending(
        flow, work_id, crash_at, uninjected
    )
    document["context_class"] = "coauthored_output"
    document["receipt"]["context_class"] = "coauthored_output"

    refused_variant_changes_nothing(
        flow,
        work_root,
        snapshot_tree,
        paths,
        path,
        operation_id,
        document,
        lambda: flow.write(work_id, "A draft.\n", operation_id=operation_id),
    )


def test_the_wrong_supersedes_shape_changes_nothing(
    flow, crash_at, uninjected, work_root, snapshot_tree
):
    """B10.5 end to end: an edit that names nothing it replaces installs nothing"""
    work_id, operation_id, paths, path, document, drafted = edit_pending(
        flow, crash_at, uninjected
    )
    supersedes_ref = drafted["artifact_ref"]
    expected = drafted["sha256"]
    assert document["supersedes_ref"] == supersedes_ref
    document["supersedes_ref"] = None

    refused_variant_changes_nothing(
        flow,
        work_root,
        snapshot_tree,
        paths,
        path,
        operation_id,
        document,
        lambda: flow.edit_inline(
            work_id,
            "In my own words.\n",
            supersedes_ref,
            expected,
            operation_id=operation_id,
        ),
    )


# -- B11: the stored evidence list is the writer's evidence list ----------


def artifact_pending_with_inputs(flow, crash_at, uninjected, entries, *, second=False):
    """A crashed ``write_artifact`` whose pinned evidence is replaced wholesale."""
    work_id = flow.started()
    if second:
        flow.write(work_id, "A first draft.\n")
    _, _, _, document = content_pending(flow, work_id, crash_at, uninjected)
    assert document["effect"] == "write_artifact"
    document["expected_inputs"] = list(entries)
    return document


def refused_evidence(document):
    with pytest.raises(WorkError) as excinfo:
        store.parse_intent(document)
    assert excinfo.value.code == "invalid_request"
    return excinfo.value


def test_stored_evidence_uses_the_writer_ceiling(flow, crash_at, uninjected):
    """B11.1 — one entry past the contract's 32 is refused, not tolerated to 64"""
    assert control.MAX_EVIDENCE_ENTRIES == service.MAX_BASED_ON_ENTRIES == 32
    entries = [
        {"ref": f"src-{index + 1:04d}", "sha256": f"{index:064x}"}
        for index in range(control.MAX_EVIDENCE_ENTRIES + 1)
    ]
    document = artifact_pending_with_inputs(flow, crash_at, uninjected, entries)

    refused_evidence(document)

    document["expected_inputs"] = entries[: control.MAX_EVIDENCE_ENTRIES]
    assert len(store.parse_intent(document).expected_inputs) == 32


def test_stored_evidence_refuses_the_same_ref_twice(flow, crash_at, uninjected):
    """B11.2 — one reference, two digests, is a list the request parser refuses"""
    entries = [
        {"ref": "art-0001", "sha256": "a" * 64},
        {"ref": "art-0001", "sha256": "b" * 64},
    ]
    document = artifact_pending_with_inputs(flow, crash_at, uninjected, entries)

    refused_evidence(document)


def test_stored_evidence_refuses_another_subjects_approved_text(
    flow, crash_at, uninjected
):
    """B11.3 — an approved input may only name this record's own subject"""
    assert flow.subject == "career"
    foreign = "approved:decision-memo/w-0001/artifacts/0001-letter.md"
    own = f"approved:{flow.subject}/w-0001/artifacts/0001-letter.md"
    document = artifact_pending_with_inputs(
        flow, crash_at, uninjected, [{"ref": foreign, "sha256": "c" * 64}]
    )

    refused_evidence(document)

    # Only the subject was wrong: the identical path under this record's own
    # subject is a reference the writer can have emitted.
    document["expected_inputs"] = [{"ref": own, "sha256": "c" * 64}]
    assert store.parse_intent(document).expected_inputs[0]["ref"] == own


def test_stored_evidence_refuses_an_artifact_citing_itself(
    flow, crash_at, uninjected
):
    """B11.4 — the artifact being created cannot be its own input"""
    document = artifact_pending_with_inputs(
        flow, crash_at, uninjected, [], second=True
    )
    assert document["ref"] == "art-0002"
    document["expected_inputs"] = [{"ref": "art-0002", "sha256": "d" * 64}]

    refused_evidence(document)

    # The revision it actually follows is still legal evidence.
    document["expected_inputs"] = [{"ref": "art-0001", "sha256": "d" * 64}]
    assert store.parse_intent(document).expected_inputs[0]["ref"] == "art-0001"


def test_the_evidence_rules_have_exactly_one_definition():
    """B12 — neither parser carries its own copy of a limit, and the store has
    no effect vocabulary of its own to disagree with"""
    for gone in (
        "MAX_EXPECTED_INPUTS",
        "MAX_PINNED_REF_CHARS",
        "PENDING_VARIANTS",
        "PendingVariant",
    ):
        assert not hasattr(store, gone), gone
    assert service.MAX_BASED_ON_ENTRIES == control.MAX_EVIDENCE_ENTRIES
    assert service.MAX_QUALIFIED_REF_CHARS == control.MAX_EVIDENCE_REF_CHARS
    # The store never names a limit or a provenance class itself; it looks up
    # the row the contract module resolved.
    store_source = Path(store.__file__).read_text(encoding="utf-8")
    assert "control.variant_for(" in store_source
    assert store_source.count("PENDING_VARIANTS") == store_source.count(
        "control.PENDING_VARIANTS"
    )
