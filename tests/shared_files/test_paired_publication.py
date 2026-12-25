"""Paired Word/PDF publication. Incomplete pairs never become current."""
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from core.shared_files.artifacts import generate
from core.shared_files.broker import Broker, Context
from core.shared_files.providers import import_offline, snapshot


def _heads(broker):
    return {broker.versions[ref].path: ref for ref in broker.heads.values()}


@pytest.fixture
def store():
    broker = Broker(seed=False, owner="fixture")
    broker.grant("CoS", "Professional", {"create", "read", "revise"})
    return broker


@pytest.fixture
def ctx():
    return Context("CoS", "fixture", chat="career")


def test_interrupt_after_word_keeps_previous_pair(store, ctx):
    doc = store.add("Professional", "Cycle/General.docx", generate("docx", "first"))
    pdf = store.add("Professional", "Cycle/General.pdf", generate("pdf", "first"))
    nxt = generate("docx", "interrupted")
    store.save(ctx, "interrupt-doc", nxt, base=doc.ref)
    now = _heads(store)
    assert now[doc.path] == doc.ref
    assert now[pdf.path] == pdf.ref
    store.save(ctx, "interrupt-pdf", generate("pdf", "interrupted"), base=pdf.ref)
    now = _heads(store)
    assert now[doc.path] != doc.ref
    assert now[pdf.path] != pdf.ref
    assert store.read(ctx, now[doc.path]).data == nxt


def test_retry_same_operation_is_stable(store, ctx):
    doc = store.add("Professional", "Cycle/Product.docx", generate("docx", "v1"))
    pdf = store.add("Professional", "Cycle/Product.pdf", generate("pdf", "v1"))
    body = generate("docx", "v2")
    first = store.save(ctx, "update-Product.docx", body, base=doc.ref)
    second = store.save(ctx, "update-Product.docx", body, base=doc.ref)
    assert first.ref == second.ref
    assert _heads(store)[doc.path] == doc.ref
    store.save(ctx, "update-Product.pdf", generate("pdf", "v2"), base=pdf.ref)
    assert _heads(store)[doc.path] == first.ref


def test_revoke_during_publish_keeps_previous_pair(store, ctx):
    doc = store.add("Professional", "Cycle/Letter.docx", generate("docx", "keep"))
    pdf = store.add("Professional", "Cycle/Letter.pdf", generate("pdf", "keep"))
    store.save(ctx, "rev-doc", generate("docx", "next"), base=doc.ref)
    store.grant("CoS", "Professional", set())
    with pytest.raises(PermissionError):
        store.save(ctx, "rev-pdf", generate("pdf", "next"), base=pdf.ref)
    now = _heads(store)
    assert now[doc.path] == doc.ref
    assert now[pdf.path] == pdf.ref


def test_restart_recovers_last_complete_pair(store, ctx, tmp_path):
    doc = store.add("Professional", "Cycle/Resume.docx", generate("docx", "sealed"))
    pdf = store.add("Professional", "Cycle/Resume.pdf", generate("pdf", "sealed"))
    store.save(ctx, "r-doc", generate("docx", "next"), base=doc.ref)
    key = Fernet.generate_key()
    archive = tmp_path / "history"
    snapshot(store, key, archive)
    recovered = import_offline(key, archive)
    heads = _heads(recovered)
    assert recovered.versions[heads[doc.path]].data == doc.data
    assert recovered.versions[heads[pdf.path]].data == pdf.data


def test_independent_formats_of_the_same_stem_still_publish(store, ctx):
    """F10-style creates are not a Word/PDF pair until both exist and one is revised."""
    word = store.save(ctx, "new-Brief.docx", generate("docx", "brief"), space="Professional", name="Brief.docx")
    pdf = store.save(ctx, "new-Brief.pdf", generate("pdf", "brief"), space="Professional", name="Brief.pdf")
    heads = _heads(store)
    assert heads[word.path] == word.ref
    assert heads[pdf.path] == pdf.ref


def test_concurrent_side_does_not_publish_a_mix(store, ctx):
    doc = store.add("Professional", "Cycle/Pair.docx", generate("docx", "a"))
    pdf = store.add("Professional", "Cycle/Pair.pdf", generate("pdf", "a"))
    store.save(ctx, "one-doc", generate("docx", "b"), base=doc.ref)
    store.save(ctx, "two-doc", generate("docx", "c"), base=doc.ref)
    now = _heads(store)
    assert now[doc.path] == doc.ref
    assert now[pdf.path] == pdf.ref
