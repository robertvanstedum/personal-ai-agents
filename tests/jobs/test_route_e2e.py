"""Regression for the weekly functional routes, end to end on a temp tree with a stub embedder (28 Nov 2026).

Robert: "the end-to-end check goes into regression tests (CI)". The production weekly run (scripts/jobs/functional_weekly.py)
asks the same questions of the live system; these tests prove the paths themselves on every PR:

* chat -> Vault: the Mac's canary-emit puts the fixed canary on the master shelf through a canary-only inbox; the real
  Vault sync (file:// for S3) and the production apply carry it over; a meaning index over production's shelf finds it by
  keyword and by meaning (``route_check canary``); a keyword-only index is a fail (``meaning_missing``), not a pass.
* synthetic never mixes with real: real records are untouched, the real inbox is never read, ordinary Asks never see the
  canary, and the check writes no query-log line.
* MC's search: a meaning index built with the expected access rules passes ``route_check mc``; any other index fails.
"""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.memory_ask import querylog, route_check
from core.memory_index import career_filter, indexer, mc_index, policy, search, store
from core.memory_index.embedder import PIN_DIGEST_FULL
from core.memory_shelf import canary
from tests.memory_index.helpers import FakeEmbedder, add_record, make_shelf, tree_digest

ROOT = Path(__file__).resolve().parents[2]


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EMIT = _load("canary_emit_job", "scripts/jobs/canary_emit.py")


def pinned():
    return FakeEmbedder(digest=PIN_DIGEST_FULL)


# ── chat -> Vault, the whole path: Mac emit, sync, production apply, Ask by keyword and meaning ─────────────────────

@pytest.fixture
def world(tmp_path):
    E = _load("sync_e2e_fixture", "scripts/vault/sync_e2e_fixture.py")
    from tests.memory_backup.test_production_transport import make_age
    age_bin, recipient, identity = make_age(tmp_path)
    w = E.World(tmp_path / "e2e", age_bin, recipient, identity)
    E.seed(w)                                                    # three real-looking synthetic records, synced and applied
    return E, w


def test_the_canary_travels_from_the_mac_to_production_and_is_found_by_keyword_and_meaning(world, tmp_path):
    E, w = world
    real_inbox = tmp_path / "real-inbox"
    real_inbox.mkdir()
    (real_inbox / "private-notes.json").write_text('{"not": "for the canary job"}')
    before_real = {rid: w.shelf.find_record(rid).read_bytes() for rid in w.ids.values()}

    now = w.clock.t
    jobs = tmp_path / "jobs"
    assert EMIT.run(jobs_root=jobs, shelf=w.shelf, canary_inbox=tmp_path / "canary-inbox", now=lambda: now,
                    sender=lambda text: "not_sent") == 0
    own = json.loads((jobs / "canary-emit.json").read_text())
    assert own["state"] == "ok" and own["results"] == {"day": now.strftime("%Y-%m-%d"), "inbox": "taken"}
    assert (real_inbox / "private-notes.json").exists()                     # the real inbox is never read or moved
    assert {rid: w.shelf.find_record(rid).read_bytes() for rid in w.ids.values()} == before_real

    E.converge(w)                                                            # vault-sync and vault-apply, as scheduled
    prod_shelf = w.serving() / "shelf"
    day = now.strftime("%Y-%m-%d")

    # production's served index here is keyword-only: found by keyword alone is a FAIL, not a pass
    keyword_only = w.serving() / "index" / "memory.sqlite"
    verdict = route_check.canary([day], shelf_root=prod_shelf, embedder=pinned(), index_path=keyword_only)
    assert verdict == {"result": "fail", "code": "meaning_missing", "days": 1}

    meaning = tmp_path / "prod-meaning.sqlite"
    assert indexer.update(prod_shelf, pinned(), index_path=meaning, min_free_bytes=0)["code"] == "ok"
    verdict = route_check.canary(["2026-01-01", day], shelf_root=prod_shelf, embedder=pinned(), index_path=meaning)
    assert verdict == {"result": "pass", "code": "found_keyword_and_meaning", "day": day}
    assert not querylog.path_for(meaning).exists()                           # monitoring leaves no query-log line

    # ordinary Asks never see the canary; the canary check never sees real records
    plain = search.search(canary.TURNS[0][1], shelf_root=prod_shelf, embedder=pinned(), index_path=meaning,
                          caller=policy.Caller(tier="all"), k=5)
    assert all("canary" not in h["file"] for h in plain["keyword"] + plain["meaning"])


def test_no_canary_this_week_is_a_fail(world, tmp_path):
    E, w = world
    meaning = tmp_path / "m.sqlite"
    assert indexer.update(w.serving() / "shelf", pinned(), index_path=meaning, min_free_bytes=0)["code"] == "ok"
    out = route_check.canary(["2026-10-18", "2026-10-19"], shelf_root=w.serving() / "shelf", embedder=pinned(),
                             index_path=meaning)
    assert out["result"] == "fail" and out["code"] == "missing"


def test_this_weeks_canary_is_found_after_many_weeks(tmp_path):
    """The job's own records, week after week: the sixth week used to read ``missing`` behind five older canaries."""
    shelf, index = make_shelf(tmp_path), tmp_path / "weeks.sqlite"
    sunday = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)
    for week in range(8):
        now = sunday + timedelta(days=7 * week)
        assert EMIT.put_on_shelf(shelf, tmp_path / "canary-inbox", now)["inbox"] == "taken"
        assert indexer.update(shelf.root, pinned(), index_path=index, min_free_bytes=0)["code"] == "ok"
        monday = now + timedelta(days=1)
        days = [(monday - timedelta(days=n)).strftime("%Y-%m-%d") for n in (1, 2, 3, 0)]        # as functional_weekly asks
        out = route_check.canary(days, shelf_root=shelf.root, embedder=pinned(), index_path=index)
        assert out == {"result": "pass", "code": "found_keyword_and_meaning", "day": now.strftime("%Y-%m-%d")}, week
    skipped = route_check.canary(["2027-02-07"], shelf_root=shelf.root, embedder=pinned(), index_path=index)
    assert skipped["code"] == "missing"                                        # an older canary never stands in for a missed week


def test_canary_emit_only_ever_takes_canary_files(tmp_path):
    shelf = make_shelf(tmp_path)
    folder = tmp_path / "canary-inbox"
    folder.mkdir()
    (folder / "slipped-in.json").write_text(json.dumps({"format": "minimoi-canary/1", "id": "canary-2026-10-04",
                                                        "turns": [{"speaker": "human", "text": "real words"}]}))
    digest = tree_digest(shelf.root)
    out = EMIT.put_on_shelf(shelf, folder, datetime(2026, 10, 4, 18, 0, tzinfo=timezone.utc))
    assert out["day"] == "2026-10-04"
    records = list(shelf.list_records(canary=True))
    assert len(records) == 1                                                   # only the fixed canary went on
    assert (folder / "slipped-in.json").exists()                              # a look-alike with other words stays out
    assert tree_digest(shelf.root) != digest
    again = EMIT.put_on_shelf(shelf, folder, datetime(2026, 10, 4, 19, 0, tzinfo=timezone.utc))
    assert again["inbox"] in ("already", "taken") and len(list(shelf.list_records(canary=True))) == 1


# ── MC's minimoi_vault_search index: meaning-labelled and career-filtered ──────────────────────────────────────────

CAREER = "Help me tighten my resume and the cover letter for the recruiter."


def mc_world(tmp_path):
    shelf = make_shelf(tmp_path)
    add_record(shelf, "codex", "c-index", [("human", "How do we index and search the vault quickly?"),
                                           ("assistant", "Index the shelf, then search by keyword and meaning.")], normalizer=5)
    add_record(shelf, "grok", "g-career", [("human", "Draft a cover letter for the hiring manager."),
                                           ("assistant", "Here is a cover letter. " + CAREER),
                                           ("human", "Now the job search plan and my resume."),
                                           ("assistant", "Week one: recruiters and the LinkedIn profile.")])
    full = tmp_path / "full.sqlite"
    assert indexer.update(shelf.root, pinned(), index_path=full, min_free_bytes=0)["code"] == "ok"
    return shelf, full


@pytest.fixture
def restricted(monkeypatch):
    """An instance whose default rules limit what MC sees."""
    monkeypatch.setattr(career_filter, "DEFAULT_RULES", career_filter.DEFAULT_RULES.with_name("career_filter.restricted.json"))


def test_career_material_is_no_fault_while_the_rules_limit_nothing(tmp_path):
    """Production, 30 Nov and 7 Dec 2026: the check failed on material the owner lets MC see."""
    shelf, full = mc_world(tmp_path)
    mc = tmp_path / "mc.sqlite"
    assert mc_index.build(shelf.root, mc, career_filter.load(), release="r1", embedder=pinned(), donor_path=full)["kind"] == "meaning"
    served = search.search(route_check.CAREER_QUERY, shelf_root=shelf.root, embedder=pinned(), index_path=mc,
                           caller=policy.Caller(tier="all", scopes=("robert",)), k=5)
    assert any("cover letter" in h["passage"] for h in served["keyword"])
    out = route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc, expect_digest=career_filter.load().digest[:12])
    assert (out["result"], out["code"]) == ("pass", "meaning_labelled_and_rules_kept"), out


def test_an_index_still_built_with_the_old_limits_fails_the_mc_check(tmp_path):
    shelf, full = mc_world(tmp_path)
    old = career_filter.load(career_filter.DEFAULT_RULES.with_name("career_filter.restricted.json"))
    mc = tmp_path / "mc.sqlite"
    mc_index.build(shelf.root, mc, old, release="r1", embedder=pinned(), donor_path=full)
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc,
                          expect_digest=career_filter.load().digest[:12])["code"] == "career_filter_changed"


def test_an_index_that_holds_records_back_fails_even_when_it_names_the_open_rules(tmp_path):
    shelf, full = mc_world(tmp_path)
    mc = tmp_path / "mc.sqlite"
    old = career_filter.load(career_filter.DEFAULT_RULES.with_name("career_filter.restricted.json"))
    mc_index.build(shelf.root, mc, old, release="r1", embedder=pinned(), donor_path=full)
    con = store.connect(mc)
    store.set_meta(con, **indexer.career_meta(career_filter.load()))
    con.commit()
    con.close()
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc,
                          expect_digest=career_filter.load().digest[:12])["code"] == "records_held_back"


def test_mc_index_passes_when_meaning_labelled_and_career_filtered(tmp_path, restricted):
    shelf, full = mc_world(tmp_path)
    f = career_filter.load()
    mc = tmp_path / "mc.sqlite"
    assert mc_index.build(shelf.root, mc, f, release="r1", embedder=pinned(), donor_path=full)["kind"] == "meaning"
    out = route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc)
    assert out["result"] == "pass" and out["code"] == "meaning_labelled_and_rules_kept", out
    assert out["career_hits"] == 0 and out["meaning_hits"] > 0
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc,
                          expect_digest="000000")["code"] == "career_filter_changed"
    assert not querylog.path_for(mc).exists()


def test_engineering_words_that_look_like_career_words_do_not_fail_the_mc_check(tmp_path, restricted):
    """Where the rules do limit, "resume" the verb is not a career turn."""
    shelf, full = mc_world(tmp_path)
    add_record(shelf, "codex", "c-resume", [("human", "Resume the build and search for the job that stopped."),
                                            ("assistant", "I presumed the index job would resume from the last batch.")], normalizer=5)
    for n in range(12):                                # enough other turns that "resume" is not dropped from the query as a common word
        add_record(shelf, "codex", f"c-other-{n}", [("human", f"Note {n} on the database container."),
                                                    ("assistant", f"Container {n} restarted cleanly.")], normalizer=5)
    assert indexer.update(shelf.root, pinned(), index_path=full, min_free_bytes=0)["code"] == "ok"
    mc = tmp_path / "mc.sqlite"
    assert mc_index.build(shelf.root, mc, career_filter.load(), release="r1", embedder=pinned(), donor_path=full)["kind"] == "meaning"
    served = search.search(route_check.CAREER_QUERY, shelf_root=shelf.root, embedder=pinned(), index_path=mc,
                           caller=policy.Caller(tier="all", scopes=("robert",)), k=5)
    assert any("resume" in h["passage"].lower() for h in served["keyword"])    # the career question does reach those turns
    out = route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc)
    assert (out["result"], out["career_hits"]) == ("pass", 0), out


def test_a_career_turn_in_an_index_that_claims_the_filter_is_caught(tmp_path, restricted):
    """The index names the MC profile and the right digest, but its turns were never filtered."""
    shelf, full = mc_world(tmp_path)
    con = store.connect(full)
    store.set_meta(con, **indexer.career_meta(career_filter.load()))
    con.commit()
    con.close()
    out = route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=full, expect_digest=career_filter.load().digest[:12])
    assert out["code"] == "career_turn_served" and out["career_hits"] > 0


LOOKS_NEUTRAL = "Resume the build and search for the job that stopped."
LONG_TURN = "\n".join([LOOKS_NEUTRAL] * 20 + [f"Line {n} of the container log." for n in range(80)] + ["Talent acquisition wrote back."])


@pytest.mark.parametrize("turns", [
    [("human", LONG_TURN)],                                                                   # the career words are in another part of the turn
    [("human", LOOKS_NEUTRAL), ("assistant", "Talent acquisition wrote back.")],              # ... or in the turn next to it
], ids=["same-turn", "neighbour"])
def test_a_served_turn_the_filter_drops_is_caught_even_when_its_passage_reads_neutral(tmp_path, restricted, turns):
    shelf, full, rules = make_shelf(tmp_path), tmp_path / "full.sqlite", career_filter.load()
    add_record(shelf, "codex", "c-mixed", turns, normalizer=5)
    for n in range(12):
        add_record(shelf, "codex", f"c-other-{n}", [("human", f"Note {n} on the database container."),
                                                    ("assistant", f"Container {n} restarted cleanly.")], normalizer=5)
    assert indexer.update(shelf.root, pinned(), index_path=full, min_free_bytes=0)["code"] == "ok"
    con = store.connect(full)
    store.set_meta(con, **indexer.career_meta(rules))                          # claims the filter, never had it
    con.commit()
    con.close()
    served = search.search(route_check.CAREER_QUERY, shelf_root=shelf.root, embedder=pinned(), index_path=full,
                           caller=policy.Caller(tier="all", scopes=("robert",)), k=5)
    neutral = [h for h in served["keyword"] if not rules.matches(h["passage"])]
    assert neutral and route_check._career_turns(rules, shelf.root, neutral) == len(neutral)
    out = route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=full)
    assert out["code"] == "career_turn_served" and out["career_hits"] > 0


def test_unreadable_rules_never_pass_the_mc_check(tmp_path, monkeypatch):
    shelf, full = mc_world(tmp_path)
    mc = tmp_path / "mc.sqlite"
    mc_index.build(shelf.root, mc, career_filter.load(), release="r1", embedder=pinned(), donor_path=full)
    empty = tmp_path / "rules.json"
    empty.write_text("not json")
    monkeypatch.setattr(career_filter, "DEFAULT_RULES", empty)
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=mc) == {"result": "fail", "code": "career_rules_unusable"}


def test_an_unfiltered_or_keyword_only_index_fails_the_mc_check(tmp_path):
    shelf, full = mc_world(tmp_path)
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=full)["code"] == "not_mc_profile"
    keyword = tmp_path / "mc-keyword.sqlite"
    assert mc_index.build(shelf.root, keyword, career_filter.load(), release="r1")["kind"] == "keyword"
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=keyword)["result"] == "fail"
    assert route_check.mc(shelf_root=shelf.root, embedder=pinned(), index_path=tmp_path / "none.sqlite")["result"] == "fail"


def test_the_embedder_check_needs_the_pinned_model(tmp_path):
    from core.memory_index.embedder import PinMismatch
    assert route_check.embedder_check(pinned()) == {"result": "pass", "code": "pinned_and_embeds", "dims": 768}
    assert route_check.embedder_check(FakeEmbedder(down=True))["code"] == "embedder_unavailable"
    with pytest.raises(PinMismatch):
        route_check.embedder_check(FakeEmbedder(digest="0" * 64))


def test_route_check_cli_prints_one_line_of_codes_only(tmp_path, capsys):
    shelf, full = mc_world(tmp_path)
    assert route_check.main(["mc", "--shelf-root", str(shelf.root), "--index", str(full)], embedder=pinned()) == 1
    line = capsys.readouterr().out.strip()
    assert json.loads(line) == {"result": "fail", "code": "not_mc_profile"} and "\n" not in line
