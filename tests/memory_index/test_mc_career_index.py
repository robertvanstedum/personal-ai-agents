"""MC's Vault index (#594): career material filtered out at index time, served only by a profile-checked Ask. Synthetic records only."""
import json
import os
import sqlite3
import subprocess
from pathlib import Path

import pytest

from core.memory_ask import identity, service
from core.memory_index import career_filter, indexer, mc_index, policy, search, store
from core.memory_sync import apply
from core.memory_backup.backup import BackupError
from .helpers import add_record, make_shelf

RAW = policy.Caller(tier="all", scopes=("robert",), agent="mc", entry_point="tool")
CAREER = "Help me tighten my resume and the cover letter for the recruiter."


class NoModel:
    def release(self):
        pass

    def check_pin(self):
        from core.memory_index.embedder import EmbedderUnavailable
        raise EmbedderUnavailable("keyword only")


@pytest.fixture
def no_vec(monkeypatch):
    for mod in (store, indexer, search):
        monkeypatch.setattr(mod, "sqlite_vec", None)


def rules(tmp_path, name="rules.json", mode=0o600, **doc):
    path = tmp_path / name
    path.write_text(json.dumps({"schema": career_filter.SCHEMA, **doc}))
    os.chmod(path, mode)
    return path


def shelf_world(tmp_path):
    shelf = make_shelf(tmp_path)
    ids = {
        # Engineering talk with one career aside: the aside and its neighbours go, the rest stays findable.
        "mixed": add_record(shelf, "claude-code", "cc-mixed", [
            ("human", "Why does the vault-apply index runner hold the CoS records?"),
            ("assistant", "The pinned portal image predates the provider table."),
            ("human", "Unrelated: " + CAREER),
            ("assistant", "Sure, send both drafts and I will mark them up."),
            ("human", "Back to work: rebuild the keyword index after the runner moves."),
            ("assistant", "Run vault-apply with the rebuild flag once."),
            ("human", "And the turn after that one stays too."),
            ("assistant", "Yes, the window is one turn each side.")], normalizer=3),
        # A conversation that is mostly career: held whole.
        "career": add_record(shelf, "grok", "g-career", [
            ("human", "Draft a cover letter for the hiring manager."),
            ("assistant", "Here is a cover letter that leads with the platform work."),
            ("human", "Now the job search plan for next month."),
            ("assistant", "Week one: recruiters and the LinkedIn profile.")]),
        "plain": add_record(shelf, "codex", "c-plain", [
            ("human", "Add the quartz telemetry probe to the health job."),
            ("assistant", "Done: the quartz probe reports every five minutes.")], normalizer=5),
    }
    return shelf, ids


def keyword(shelf, index, q):
    return search.search(q, shelf_root=shelf.root, embedder=NoModel(), index_path=index, caller=RAW, k=5)["keyword"]


RESTRICTED = career_filter.DEFAULT_RULES.with_name("career_filter.restricted.json")


# ── the rules ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_generic_rules_load_and_match_career_words_not_engineering_ones():
    f = career_filter.load(RESTRICTED)
    for text in ("Talked to a recruiter", "updated my resume for them", "the CV is ready", "job applications", "cover letter"):
        assert f.matches(text), text
    # Shapes that reached MC's index on Dev, 14 Nov (synthetic paraphrases): a resume named or qualified, not the verb.
    for text in ("Compare my new resume to my old resume", "01-resume-new.docx", "is there a section in this resume",
                 "log a spec on career resume updates", "[Original Resume B](/x)", "I have Resume A (July)",
                 "workspace/_NewDomains/resume/package-lock.json"):
        assert f.matches(text), text
    for text in ("resume the build", "CVE fix", "career-sync mounts", "background check job", "HTTP interview handler",
                 "the build will resume after the deploy", "could not resume a lead-blocked task", "resume a task",
                 "enough for iCloud to resume downloading", "resume-from-checkpoint flag"):
        assert not f.matches(text), text


def test_the_default_rules_limit_nothing(tmp_path):
    """The owner, 7 Dec 2026: on this instance both partners see everything in the Vault."""
    f = career_filter.load()
    assert not f.terms and not f.exclude_providers and not f.exclude_records
    assert f.record_reason({"id": "X", "source": "minimoi-cos:prod:cosc-1", "normalized": {"title": "My resume"}}) is None
    # production's own rules file names no thresholds and its private file is empty: the same rules, so the same digest
    host = career_filter.load(rules(tmp_path, "host.json", terms=[], exclude_providers=[], exclude_records=[]),
                              rules(tmp_path, "private.json", terms=[], exclude_providers=[], exclude_records=[]))
    assert host.digest == f.digest


def test_the_weekly_check_expects_the_default_rules():
    """Changing the rules without the check (or the other way round) fails here, not on a Monday in production."""
    routes = json.loads((career_filter.DEFAULT_RULES.parents[1] / "services.json").read_text())["routes"]
    expected = next(r for r in routes if r["id"] == "mc-vault")["args"]["expect_digest"]
    assert career_filter.load().digest.startswith(expected) and len(expected) == 12


def test_mc_s_index_under_the_default_rules_finds_everything(tmp_path, no_vec):
    shelf, _ = shelf_world(tmp_path)
    cos = add_record(shelf, "minimoi-cos", "prod:cosc-0123456789ab", [("human", "Plan the walnut offsite."),
                                                                    ("assistant", "The walnut offsite is on Friday.")])
    full, mc = tmp_path / "full.sqlite", tmp_path / "mc.sqlite"
    assert indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)["code"] == "ok"
    assert mc_index.build(shelf.root, mc, career_filter.load(), release="r1")["code"] == "ok"
    assert [h["record_id"] for h in keyword(shelf, mc, "walnut offsite")][:1] == [cos]
    for q in ("cover letter", "recruiter", "walnut offsite", "quartz telemetry probe"):
        assert [h["chunk_id"] for h in keyword(shelf, mc, q)] == [h["chunk_id"] for h in keyword(shelf, full, q)], q
    mc_index.build(shelf.root, mc, career_filter.load(RESTRICTED), release="r1")      # tuned back: the same index path, rebuilt
    assert keyword(shelf, mc, "walnut offsite") == [] and keyword(shelf, mc, "recruiter") == []
    assert keyword(shelf, mc, "quartz telemetry probe")


def test_the_restricted_rules_keep_cos_conversations_out_of_mc_s_index():
    """The limits of 14 Nov 2026, kept for an instance that wants its partners separated."""
    f = career_filter.load(RESTRICTED)
    assert f.exclude_providers == {"minimoi-cos"} and f.record_threshold == 3
    assert f.record_reason({"id": "X", "source": "minimoi-cos:prod:cosc-1"}) == career_filter.CAREER_EXCLUDED
    assert f.record_reason({"id": "X", "source": "minimoi-mc:production:c-1"}) is None


def test_private_rules_merge_stricter_and_must_be_owner_only(tmp_path):
    base = rules(tmp_path, "base.json", terms=["recruiter"], record_threshold=3, record_fraction=0.2, turn_window=1)
    private = rules(tmp_path, "private.json", terms=["Acme Rockets"], record_threshold=2, record_fraction=0.1, turn_window=2,
                    exclude_providers=["minimoi-cos"])
    f = career_filter.load(base, private)
    assert f.matches("an offer from acme rockets") and f.matches("a recruiter")
    assert (f.record_threshold, f.record_fraction, f.turn_window, f.has_private) == (2, 0.1, 2, True)
    assert f.exclude_providers == {"minimoi-cos"}
    assert f.digest != career_filter.load(base).digest
    os.chmod(private, 0o644)
    with pytest.raises(career_filter.FilterError) as exc:
        career_filter.load(base, private)
    assert exc.value.code == "filter_insecure"


@pytest.mark.parametrize("doc", [{"terms": ["("]}, {"terms": "recruiter"}, {"record_threshold": 0}, {"extra": 1},
                                 {"exclude_records": ["not-an-id"]}, {"record_fraction": 2}])
def test_malformed_rules_are_refused(tmp_path, doc):
    with pytest.raises(career_filter.FilterError) as exc:
        career_filter.load(rules(tmp_path, **doc))
    assert exc.value.code == "filter_invalid"


def test_production_refuses_without_the_private_rules(tmp_path):
    with pytest.raises(career_filter.FilterError) as exc:
        career_filter.load(None, None, require_private=True)
    assert exc.value.code == "filter_missing"
    with pytest.raises(career_filter.FilterError):
        career_filter.load(None, tmp_path / "absent.json", require_private=True)


# ── index time ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_mc_index_never_holds_career_turns_but_keeps_the_rest(tmp_path, no_vec):
    shelf, ids = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    full, mc = tmp_path / "full.sqlite", tmp_path / "mc.sqlite"
    assert indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)["code"] == "ok"
    out = indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0, career=f)
    assert out["code"] == "ok" and out["held"] == {"career_excluded": 1} and out["career_turns_excluded"] >= 3
    for q in ("resume", "cover letter", "recruiter", "drafts", "hiring manager", "LinkedIn"):
        assert keyword(shelf, full, q), q                                  # the full index (CoS) still finds it
        assert keyword(shelf, mc, q) == [], q                              # MC never can
    hits = keyword(shelf, mc, "vault-apply runner")
    assert hits and {h["record_id"] for h in hits} == {ids["mixed"]}
    assert keyword(shelf, mc, "turn after that one stays")                 # outside the window: kept
    assert keyword(shelf, mc, "quartz telemetry probe")[0]["chair"] == "Codex"
    con = store.connect(mc, readonly=True)
    try:
        meta = store.get_meta(con)
        assert meta["profile"] == "mc" and meta["career_filter_digest"] == f.digest
        assert con.execute("SELECT state, reason FROM records WHERE record_id=?", (ids["career"],)).fetchone() == \
            ("held", "career_excluded")
    finally:
        con.close()


def test_a_filtered_index_is_never_patched_unfiltered_or_with_other_rules(tmp_path, no_vec):
    shelf, _ = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    mc, full = tmp_path / "mc.sqlite", tmp_path / "full.sqlite"
    indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0, career=f)
    indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)
    assert indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0)["code"] == indexer.CAREER_MISMATCH
    other = career_filter.load(rules(tmp_path, terms=["zebra"]))
    assert indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0, career=other)["code"] == \
        indexer.CAREER_MISMATCH
    assert indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0, career=f)["code"] == \
        indexer.CAREER_MISMATCH


def test_excluded_providers_and_owner_listed_records_are_held_whole(tmp_path, no_vec):
    shelf, ids = shelf_world(tmp_path)
    f = career_filter.load(rules(tmp_path, terms=["recruiter"], exclude_providers=["codex"], exclude_records=[ids["mixed"]]))
    mc = tmp_path / "mc.sqlite"
    out = indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0, career=f)
    assert out["held"] == {"career_excluded": 2}
    assert keyword(shelf, mc, "quartz") == [] and keyword(shelf, mc, "vault-apply") == []


def test_a_record_held_for_an_unknown_provider_heals_when_the_code_learns_it(tmp_path, no_vec, monkeypatch):
    shelf, ids = shelf_world(tmp_path)
    full = tmp_path / "full.sqlite"
    table = dict(policy.MIN_NORMALIZER)
    monkeypatch.setattr("core.memory_shelf.sessions.RETRIEVAL_MIN_NORMALIZER", {k: v for k, v in table.items() if k != "codex"})
    monkeypatch.setattr(policy, "MIN_NORMALIZER", {k: v for k, v in table.items() if k != "codex"})
    assert indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)["held"] == \
        {policy.UNKNOWN_PROVIDER: 1}
    monkeypatch.setattr("core.memory_shelf.sessions.RETRIEVAL_MIN_NORMALIZER", table)
    monkeypatch.setattr(policy, "MIN_NORMALIZER", table)
    out = indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0, only=[ids["plain"]])
    assert out["held"] == {} and keyword(shelf, full, "quartz")            # same file, no new edition: indexed now


# ── the builder ────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_build_publishes_then_is_a_noop_for_the_same_release_and_rules(tmp_path, no_vec):
    shelf, _ = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    out = tmp_path / "vault-mc" / "memory-mc.sqlite"
    first = mc_index.build(shelf.root, out, f, release="r1")
    assert first["code"] == "ok" and first["swapped"] and mc_index.verify(out, f) is None
    assert mc_index.build(shelf.root, out, f, release="r1")["code"] == "noop"
    again = mc_index.build(shelf.root, out, f, release="r2")
    assert again["code"] == "ok" and again.get("unchanged", 0) >= 2        # incremental from the published copy
    other = career_filter.load(rules(tmp_path, terms=["zebra"]))
    assert mc_index.build(shelf.root, out, other, release="r2")["code"] == "ok"   # new rules: rebuilt, not patched
    assert mc_index.verify(out, other) is None and mc_index.verify(out, f) == "verify_profile"
    assert sorted(p.name for p in out.parent.iterdir()) == [".memory-mc.sqlite.build.lock", "memory-mc.sqlite"]


def test_cli_refuses_without_private_rules_in_production(tmp_path, capsys):
    code = mc_index.main(["build", "--shelf", str(tmp_path), "--out", str(tmp_path / "x.sqlite"),
                          "--private", str(tmp_path / "absent.json"), "--require-private"])
    assert code == mc_index.EXIT_REFUSED and json.loads(capsys.readouterr().out) == {"code": "filter_missing"}
    assert not (tmp_path / "x.sqlite").exists()


# ── the Ask service ────────────────────────────────────────────────────────────────────────────────────────────────────
def test_the_mc_service_refuses_an_unfiltered_index_and_serves_the_filtered_one(tmp_path, no_vec):
    shelf, _ = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    full, mc = tmp_path / "full.sqlite", tmp_path / "mc.sqlite"
    indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)
    indexer.update(shelf.root, None, index_path=mc, keyword_only=True, min_free_bytes=0, career=f)
    reg = tmp_path / "ask" / "agents-mc.json"
    token = identity.add_agent(reg, "mc", tiers=("curated", "all"))
    headers = {"Authorization": f"Bearer {token}"}
    body = {"query": "vault-apply runner", "include_raw": True}
    wrong = service.create_app(registry_path=reg, shelf_root=shelf.root, index_path=full, embedder_factory=NoModel,
                               log_path=tmp_path / "log.jsonl", require_profile="mc").test_client()
    refused = wrong.post("/v1/ask", json=body, headers=headers)
    assert refused.status_code == 503 and refused.get_json() == {"error": "index_unfiltered"}
    right = service.create_app(registry_path=reg, shelf_root=shelf.root, index_path=mc, embedder_factory=NoModel,
                               log_path=tmp_path / "log.jsonl", require_profile="mc").test_client()
    answer = right.post("/v1/ask", json=body, headers=headers)
    assert answer.status_code == 200
    passages = [h["passage"] for h in answer.get_json()["keyword"]]
    assert passages and not any(f.matches(p) for p in passages)
    plain = service.create_app(registry_path=reg, shelf_root=shelf.root, index_path=full, embedder_factory=NoModel,
                               log_path=tmp_path / "log.jsonl").test_client()
    assert plain.post("/v1/ask", json=body, headers=headers).status_code == 200   # CoS's service: no profile, unchanged


# ── the CoS fix: vault-apply's runner follows the running portal ────────────────────────────────────────────────────────
def test_the_index_runner_can_follow_the_running_portal_image():
    image = "sha256:" + "a" * 64
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=image + "\n", stderr="")

    runner = apply.make_index_runner("docker-container:minimoi-portal", run=run)
    assert runner.image == image and calls[0][:2] == ["docker", "inspect"] and calls[0][-1] == "minimoi-portal"
    with pytest.raises(BackupError):
        apply.make_index_runner("docker-container:-rm", run=run)
    with pytest.raises(BackupError) as exc:
        apply.make_index_runner("docker-container:minimoi-portal",
                                run=lambda argv, **kw: subprocess.CompletedProcess(argv, 1, stdout="", stderr="no such"))
    assert exc.value.code == "index_runner_container_unavailable"


# ── meaning search (#660): the career filter first, the full index of the same release lends its vectors ──────────────────
class Recording:
    """FakeEmbedder with the pinned digest that records every text it is asked to embed."""

    def __new__(cls, **kw):
        from core.memory_index.embedder import PIN_DIGEST_FULL
        from .helpers import FakeEmbedder

        class _R(FakeEmbedder):
            def _embed(self, texts):
                self.seen.extend(texts)
                return super()._embed(texts)
        emb = _R(digest=PIN_DIGEST_FULL, **kw)
        emb.seen = []
        return emb


CAREER_WORDS = ("resume", "cover letter", "recruiter", "hiring manager", "job search", "linkedin")


def vector_hashes(index):
    con = store.connect(index, readonly=True)
    try:
        return {r[0] for r in con.execute("SELECT c.text_hash FROM chunks c JOIN vec v ON v.id = c.id")}
    finally:
        con.close()


def career_hashes(shelf):
    """The text hashes of every chunk on the shelf whose text is career talk (the FTS table is contentless: hash, not text)."""
    from core.memory_index import chunker
    out = set()
    for rid, _rel, path in indexer.shelf_entries(shelf.root):
        _meta, chunks = chunker.chunk_record(path.read_bytes())
        out |= {c.text_hash for c in chunks if any(w in c.text.lower() for w in CAREER_WORDS)}
    return out


def test_mc_stays_keyword_while_the_full_index_is_keyword(tmp_path):
    shelf, _ = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    full = tmp_path / "full.sqlite"
    assert indexer.update(shelf.root, None, index_path=full, keyword_only=True, min_free_bytes=0)["code"] == "ok"
    emb = Recording()
    out = mc_index.build(shelf.root, tmp_path / "mc.sqlite", f, release="r1", embedder=emb, donor_path=full)
    assert out["code"] == "ok" and out["kind"] == "keyword" and out["meaning"] == "meaning_waits_for_full_index"
    assert emb.seen == [] and mc_index.verify(tmp_path / "mc.sqlite", f) is None


def test_mc_turns_meaning_from_the_donor_and_never_embeds_or_holds_a_career_turn(tmp_path):
    shelf, ids = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    full, mc = tmp_path / "full.sqlite", tmp_path / "mc.sqlite"
    assert indexer.update(shelf.root, Recording(), index_path=full, min_free_bytes=0)["code"] == "ok"      # CoS's index: everything
    assert mc_index.build(shelf.root, mc, f, release="r1")["code"] == "ok"                                  # keyword, published
    emb = Recording()
    out = mc_index.build(shelf.root, mc, f, release="r1", embedder=emb, donor_path=full)                   # same release, new kind
    assert out["code"] == "ok" and out["kind"] == "meaning" and out["swapped"]
    assert out.get("embedded_chunks", 0) == 0 and emb.seen == []          # every kept vector came from the donor
    assert mc_index.verify(mc, f, "meaning") is None and mc_index.verify(mc, f) == "verify_not_keyword_only"
    career = career_hashes(shelf)
    assert career and vector_hashes(mc) and not (vector_hashes(mc) & career)   # no career text has a vector in MC's index
    assert vector_hashes(full) & career                                       # (the full index, CoS's, does)
    hits = search.search("runner image provider table", shelf_root=shelf.root, embedder=Recording(), index_path=mc, caller=RAW, k=5)
    assert hits["status"]["meaning"] == "ok" and {h["record_id"] for h in hits["meaning"]} <= {ids["mixed"], ids["plain"]}
    assert mc_index.build(shelf.root, mc, f, release="r1", embedder=Recording(), donor_path=full)["code"] == "noop"


def test_new_kept_text_the_donor_lacks_is_embedded_but_career_text_never_is(tmp_path):
    shelf, ids = shelf_world(tmp_path)
    f = career_filter.load(RESTRICTED)
    full, mc = tmp_path / "full.sqlite", tmp_path / "mc.sqlite"
    assert indexer.update(shelf.root, Recording(), index_path=full, min_free_bytes=0)["code"] == "ok"
    # The donor is a release behind: a new edition with one more engineering turn and one more career turn.
    add_record(shelf, "codex", "c-plain", [
        ("human", "Add the quartz telemetry probe to the health job."),
        ("assistant", "Done: the quartz probe reports every five minutes."),
        ("human", "Also chart the probe latency on the operations page."),
        ("assistant", "Charted."),
        ("human", "Separately, " + CAREER),
        ("assistant", "Send them over.")], normalizer=5)
    emb = Recording()
    out = mc_index.build(shelf.root, mc, f, release="r2", embedder=emb, donor_path=full)
    assert out["code"] == "ok" and out["kind"] == "meaning"
    sent = " ".join(emb.seen).lower()
    assert "latency" in sent or "charted" in sent or out.get("embedded_chunks", 0) == 0
    assert not any(w in sent for w in CAREER_WORDS)


def test_the_cli_takes_the_donor_from_the_one_resolved_release(tmp_path, monkeypatch, capsys):
    shelf, _ = shelf_world(tmp_path / "rel-1")
    release = tmp_path / "vault" / "releases" / "r-1"
    release.mkdir(parents=True)
    os.rename(shelf.root, release / "shelf")
    (release / "index").mkdir()
    assert indexer.update(release / "shelf", Recording(), index_path=release / "index" / "memory.sqlite", min_free_bytes=0)["code"] == "ok"
    os.symlink("releases/r-1", tmp_path / "vault" / "current")
    seen = {}
    real = mc_index.build

    def spy(shelf_root, out_path, career, **kw):
        seen.update(shelf=Path(shelf_root), **kw)
        return real(shelf_root, out_path, career, **{**kw, "embedder": Recording()})
    monkeypatch.setattr(mc_index, "build", spy)
    rc = mc_index.main(["build", "--shelf", str(tmp_path / "vault" / "current" / "shelf"), "--out", str(tmp_path / "mc" / "mc.sqlite"),
                        "--release-from", str(tmp_path / "vault" / "current"), "--embedder-url", "http://vault-embedder:11434"])
    assert rc == 0
    assert seen["donor_path"] == release.resolve() / "index" / "memory.sqlite" and seen["shelf"] == release.resolve() / "shelf"
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["kind"] == "meaning"
    assert mc_index.main(["build", "--shelf", "x", "--out", "y", "--release-from", str(tmp_path / "vault" / "current"),
                          "--donor", "z"]) == mc_index.EXIT_REFUSED
