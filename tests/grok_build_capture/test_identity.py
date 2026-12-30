from core.grok_build_capture.identity import chat_id, document_id, reconcile_chat_ids, task_id

PROJECT = "00000000-0000-4000-8000-0000000000aa"
CHAT = "00000000-0000-4000-8000-000000000001"


def test_c2_local_and_cloud_ids_reconcile_with_matching_evidence():
    rid, err = reconcile_chat_ids(
        CHAT, f"bc-{CHAT}",
        local_project=PROJECT, cloud_project=PROJECT,
        local_workspace="/invented/workspace", cloud_workspace="/invented/workspace",
    )
    assert err is None
    assert rid == f"grok-build:chat:{CHAT}"
    assert chat_id(CHAT) == chat_id(f"bc-{CHAT}") == f"grok-build:chat:{CHAT}"


def test_c2_document_and_task_ids():
    assert document_id(PROJECT, "store", "docs/example.md") == f"grok-build:{PROJECT}:doc:store:docs/example.md"
    assert "docs/example.md" in document_id(PROJECT, "store", "docs/example.md")
    assert task_id(PROJECT, "EX-1") == f"grok-build:{PROJECT}:task:EX-1"


def test_c2_mismatch_without_project_evidence_does_not_merge():
    rid, err = reconcile_chat_ids(CHAT, f"bc-{CHAT}")
    assert rid is None and err == "identity_mismatch"
    rid, err = reconcile_chat_ids(
        CHAT, f"bc-{CHAT}",
        local_project=PROJECT, cloud_project="00000000-0000-4000-8000-0000000000bb",
    )
    assert err == "identity_mismatch"
