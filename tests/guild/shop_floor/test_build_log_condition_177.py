"""Build Log item 177, Shop floor side: blocked and rework as a condition next
to the stage. The API contract of a status Save with a stage, the no-op Save,
the journal's wording, the lights and Needs you counting by condition, the
queue store rules, and the drawer's decisive logic (build_log_rules.js) run in
Node. Nothing here calls a model or the network."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from domains.guild import queue_store as qs

from floor_helpers import QUEUE_ITEMS, write_headers
from floor_helpers import load_portal, staging  # noqa: F401  (pytest fixtures)
from test_phone_briefing_no_paid_calls import (PROVIDER_MODULES, _mock_probe, assert_no_outbound,  # noqa: F401
                                               no_outbound)

API = "/guild-next/api/v1"
JS = Path(__file__).resolve().parents[3] / "minimoi_portal" / "guild_ui" / "static" / "js" / "build_log_rules.js"
NODE = shutil.which("node")


def _items(portal):
    return {i["id"]: i for i in json.loads(portal.queue_path.read_text())}


def _save(portal, client, token, item_id, to, note=None, stage=None, key=None):
    body = {"to": to, "expect_item_digest": qs.item_digest(_items(portal)[item_id]),
            "idempotency_key": key or f"c177-{item_id}-{to}-{stage or 'x'}-{len(note or '')}"}
    if note is not None:
        body["note"] = note
    if stage is not None:
        body["stage"] = stage
    return client.post(f"{API}/queue/items/{item_id}/status", json=body, headers=write_headers(token))


# ── API contract ─────────────────────────────────────────────────────────────

def test_a_condition_with_a_new_stage_keeps_the_stage(staging):
    client = staging.owner()
    token = staging.csrf(client)
    r = _save(staging, client, token, 12, "blocked", "needs a decision", stage="spec_ready")
    assert r.status_code == 200 and r.get_json()["result"] == "saved"
    item = _items(staging)[12]
    assert (item["status"], item["trouble_from"]) == ("blocked", "spec_ready")
    row = r.get_json()["item"]
    assert (row["condition"], row["condition_from"], row["stage"]) == ("blocked", "spec_ready", "spec_ready")


def test_a_stage_change_while_blocked_keeps_the_condition_and_since(staging):
    client = staging.owner()
    token = staging.csrf(client)
    assert _save(staging, client, token, 12, "blocked", "waiting").status_code == 200
    since = _items(staging)[12]["trouble_since"]
    r = _save(staging, client, token, 12, "blocked", "waiting", stage="design")
    assert r.get_json()["result"] == "saved"
    item = _items(staging)[12]
    assert (item["status"], item["trouble_from"], item["trouble_since"]) == ("blocked", "design", since)
    entry = client.get(f"{API}/queue/items/12/journal").get_json()["journal"][-1]
    assert entry["stage_edit"] and not entry["reason_edit"]
    assert entry["what"] == "blocked: stage now design"


def test_a_row_without_a_recorded_stage_can_be_given_one(staging):
    client = staging.owner()
    token = staging.csrf(client)
    assert "trouble_from" not in _items(staging)[31]                  # the fixture's legacy blocked row
    r = _save(staging, client, token, 31, "blocked", "waiting on Robert", stage="in_build")
    assert r.get_json()["result"] == "saved"
    assert _items(staging)[31]["trouble_from"] == "in_build"


def test_clearing_the_condition_returns_to_the_chosen_stage(staging):
    client = staging.owner()
    token = staging.csrf(client)
    _save(staging, client, token, 12, "rework", "tests fail")
    r = _save(staging, client, token, 12, "in_build")
    assert r.get_json()["result"] == "saved"
    item = _items(staging)[12]
    assert item["status"] == "in_build" and "trouble_from" not in item
    entry = client.get(f"{API}/queue/items/12/journal").get_json()["journal"][-1]
    assert entry["what"] == "cleared condition rework · in build"


def test_an_unchanged_save_writes_nothing(staging):
    client = staging.owner()
    token = staging.csrf(client)
    before = staging.queue_path.read_bytes()
    r = _save(staging, client, token, 7, "spec_ready")
    assert r.status_code == 200 and r.get_json()["result"] == "unchanged"
    assert "Nothing changed" in r.get_json()["message"]
    assert staging.queue_path.read_bytes() == before
    assert client.get(f"{API}/queue/items/7/journal").get_json()["journal"] == []


@pytest.mark.parametrize("stage", ["blocked", "rework", "shipped"])
def test_a_stage_that_is_not_a_stage_is_refused(staging, stage):
    client = staging.owner()
    token = staging.csrf(client)
    before = staging.queue_path.read_bytes()
    r = _save(staging, client, token, 12, "blocked", "x", stage=stage)
    assert r.status_code == 422 and r.get_json()["result"] == "invalid"
    assert staging.queue_path.read_bytes() == before


def test_the_queue_read_carries_the_issue_link(load_portal):
    items = [dict(i) for i in QUEUE_ITEMS]
    items[0]["github_issue"] = "https://github.com/robertvanstedum/personal-ai-agents/issues/9"
    items[1]["github_issue"] = "https://github.com/other/repo/issues/9"
    rows = {i["id"]: i for i in load_portal(items=items).owner().get(f"{API}/queue?scope=all").get_json()["items"]}
    assert rows[7]["github_link"] == {"href": "https://github.com/robertvanstedum/personal-ai-agents/issues/9",
                                      "label": "#9"}
    assert rows[12]["github_link"] is None


def test_api_same_key_with_another_stage_is_a_mismatch(staging):
    client = staging.owner()
    token = staging.csrf(client)
    assert _save(staging, client, token, 12, "blocked", "waiting").status_code == 200
    digest = qs.item_digest(_items(staging)[12])
    body = {"to": "blocked", "note": "waiting", "stage": "design", "expect_item_digest": digest,
            "idempotency_key": "c177-same-key-0001"}
    first = client.post(f"{API}/queue/items/12/status", json=body, headers=write_headers(token))
    assert first.get_json()["result"] == "saved" and _items(staging)[12]["trouble_from"] == "design"
    before = staging.queue_path.read_bytes()
    other = client.post(f"{API}/queue/items/12/status", json=dict(body, stage="spec_ready"),
                        headers=write_headers(token))
    assert other.status_code == 409 and other.get_json()["result"] == "idempotency_mismatch"
    assert staging.queue_path.read_bytes() == before
    repeat = client.post(f"{API}/queue/items/12/status", json=body, headers=write_headers(token)).get_json()
    assert repeat["result"] == "saved" and repeat["repeated"] and repeat["receipt_id"] == first.get_json()["receipt_id"]


def test_store_hash_includes_the_stage_only_when_sent(tmp_path):
    s, path = _store_with(tmp_path, [{"id": 1, "spec_title": "T", "status": "in_build",
                                      "last_transition_at": "2026-09-01T00:00:00Z"}])
    d = _digest(path)
    assert s.save_status(1, "blocked", expect_item_digest=d, note="w", principal="r", idempotency_key="k-stage-1",
                         stage="design").ok
    other = s.save_status(1, "blocked", expect_item_digest=d, note="w", principal="r", idempotency_key="k-stage-1",
                          stage="spec_ready")
    assert other.result == qs.IDEMPOTENCY_MISMATCH
    # A Save without a stage hashes as before, so older keys and receipts still match.
    intents = [json.loads(line) for line in (tmp_path / qs.JOURNAL_NAME).read_text().splitlines()]
    first = next(r for r in intents if r.get("kind") == "intent")
    assert first["change_hash"] == qs.change_hash("status", 1, {"status": "blocked", "blocked_reason": "w",
                                                                "stage": "design"})
    assert s.save_status(1, "done", expect_item_digest=_digest(path), principal="r", idempotency_key="k-plain-1").ok
    intents = [json.loads(line) for line in (tmp_path / qs.JOURNAL_NAME).read_text().splitlines()]
    plain = [r for r in intents if r.get("kind") == "intent"][-1]
    assert plain["change_hash"] == qs.change_hash("status", 1, {"status": "done", "blocked_reason": None})


@pytest.mark.parametrize("odd", ["shipped", None])
def test_store_never_stores_an_unknown_status_as_trouble_from(tmp_path, odd):
    s, path = _store_with(tmp_path, [{"id": 1, "spec_title": "T", "status": odd,
                                      "last_transition_at": "2026-09-01T00:00:00Z"}])
    before = path.read_bytes()
    res = s.save_status(1, "rework", expect_item_digest=_digest(path), note="why", principal="r")
    assert res.result == qs.INVALID and res.reason == qs.UNKNOWN_STAGE_REASON
    assert path.read_bytes() == before
    assert s.save_status(1, "rework", expect_item_digest=_digest(path), note="why", principal="r",
                         stage="design").ok
    assert json.loads(path.read_text())[0]["trouble_from"] == "design"


def test_api_condition_on_an_unknown_status_needs_a_stage(load_portal):
    items = [dict(i) for i in QUEUE_ITEMS] + [{"id": 50, "spec_title": "Odd", "status": "shipped",
                                               "last_transition_at": "2026-09-01T00:00:00+00:00"}]
    portal = load_portal(items=items)
    client = portal.owner()
    token = portal.csrf(client)
    before = portal.queue_path.read_bytes()
    r = _save(portal, client, token, 50, "blocked", "why")
    assert r.status_code == 422 and r.get_json()["result"] == "invalid"
    assert "Choose a stage for #50" in r.get_json()["message"]
    assert portal.queue_path.read_bytes() == before
    r = _save(portal, client, token, 50, "blocked", "why", stage="spec_ready")
    assert r.get_json()["result"] == "saved" and _items(portal)[50]["trouble_from"] == "spec_ready"


# ── Lights and Needs you count by condition ──────────────────────────────────

def test_lights_and_needs_count_the_condition(load_portal):
    items = [
        {"id": 1, "spec_title": "Held build", "status": "blocked", "trouble_from": "in_build", "trouble_reason": "w",
         "last_transition_at": "2026-09-22T10:00:00+00:00"},
        {"id": 2, "spec_title": "Sent back", "status": "rework", "trouble_from": "spec_ready", "trouble_reason": "r",
         "last_transition_at": "2026-09-23T10:00:00+00:00"},
        {"id": 3, "spec_title": "Building", "status": "in_build", "last_transition_at": "2026-09-21T10:00:00+00:00"},
    ]
    floor = load_portal(items=items).owner().get(f"{API}/floor").get_json()
    light = {l["id"]: l for l in floor["lights"]}["build_queue"]
    assert light["state"] == "red" and "1 blocked · 1 active" in json.dumps(light, ensure_ascii=False)
    assert sorted(n["tag"] for n in floor["needs"]["items"]) == ["Decide", "Rework"]


def test_condition_of_uses_the_derived_field_or_the_status():
    from minimoi_portal.guild_ui.lights import condition_of
    assert condition_of({"status": "blocked", "condition": "blocked"}) == "blocked"
    assert condition_of({"status": "rework"}) == "rework"
    assert condition_of({"status": "in_build", "condition": ""}) == ""


# ── Queue store rules ────────────────────────────────────────────────────────

def _store_with(tmp_path, items):
    path = tmp_path / "build_queue.json"
    path.write_text(json.dumps(items))
    return qs.QueueStore(str(path), in_container=False), path


def _digest(path, item_id=1):
    return qs.item_digest(next(i for i in json.loads(path.read_text()) if i["id"] == item_id))


def test_store_stage_rules(tmp_path):
    s, path = _store_with(tmp_path, [{"id": 1, "spec_title": "T", "status": "in_build",
                                      "last_transition_at": "2026-09-01T00:00:00Z"}])
    assert s.save_status(1, "blocked", expect_item_digest=_digest(path), note="w", principal="r",
                         stage="spec_ready").ok
    item = json.loads(path.read_text())[0]
    assert (item["status"], item["trouble_from"]) == ("blocked", "spec_ready")
    # The same condition, reason and stage: nothing is written.
    before = path.read_bytes()
    same = s.save_status(1, "blocked", expect_item_digest=_digest(path), note="w", principal="r", stage="spec_ready")
    assert same.result == qs.UNCHANGED and path.read_bytes() == before
    same = s.save_status(1, "blocked", expect_item_digest=_digest(path), note="w", principal="r")
    assert same.result == qs.UNCHANGED
    # blocked -> rework without a stage keeps trouble_from.
    assert s.save_status(1, "rework", expect_item_digest=_digest(path), note="r", principal="r").ok
    assert json.loads(path.read_text())[0]["trouble_from"] == "spec_ready"
    # A stage is never a condition.
    bad = s.save_status(1, "blocked", expect_item_digest=_digest(path), note="w", principal="r", stage="rework")
    assert bad.result == qs.INVALID


def test_store_unchanged_plain_status_keeps_last_transition_at(tmp_path):
    s, path = _store_with(tmp_path, [{"id": 1, "spec_title": "T", "status": "design",
                                      "last_transition_at": "2026-09-01T00:00:00Z"}])
    res = s.save_status(1, "design", expect_item_digest=_digest(path), principal="r")
    assert res.result == qs.UNCHANGED and res.current_item_digest == _digest(path)
    assert json.loads(path.read_text())[0]["last_transition_at"] == "2026-09-01T00:00:00Z"


def test_history_text_wording():
    from minimoi_portal.guild_ui.adapters.queue_reader import history_text
    assert history_text({"op": "status", "from": "in_build", "to": "blocked", "trouble_from": "in_build"}) == \
        "set condition blocked (stage in build)"
    assert history_text({"op": "status", "from": "blocked", "to": "rework", "trouble_from": "design"}) == \
        "blocked → rework (stage design)"
    assert history_text({"op": "status", "from": "rework", "to": "done"}) == "cleared condition rework · done"
    assert history_text({"op": "status", "from": "idea", "to": "design"}) == "idea → design"
    assert history_text({"op": "status", "from": "blocked", "to": "blocked", "reason_edit": True,
                         "reason_from": "a", "reason_to": "b"}) == "blocked: reason a → b"
    assert history_text({"op": "edit", "from": {"summary": None}, "to": {"summary": "x"}}) == \
        'Edited: summary empty → summary "x"'
    assert history_text({"op": "rank", "from": None, "to": 2}) == "Rank none → 2"
    assert history_text({"op": "comment", "from": "idea", "to": "idea", "comment": "hi"}) == "Comment: hi"


# ── The drawer's decisive logic, in Node ─────────────────────────────────────

SCRIPT = r"""
import * as b from './rules.mjs';
const blocked = { status: 'blocked', status_known: true, condition: 'blocked', condition_from: 'in_build', trouble_reason: 'waiting' };
const orphan = { status: 'blocked', status_known: true, condition: 'blocked', condition_from: '', trouble_reason: 'old' };
const plain = { status: 'in_build', status_known: true, condition: '', condition_from: '' };
const out = {
  stage: [b.stageOf(blocked), b.stageOf(orphan), b.stageOf(plain)],
  label: [b.stageLabel(blocked), b.stageLabel(orphan), b.stageLabel(plain)],
  stages: b.stagesFrom(['idea','design','backlog','spec_ready','in_build','blocked','deferred','cancelled','superseded','done','rework']),
  plans: {
    stage_and_condition: b.planStatusSave(plain, { stage: 'spec_ready', condition: 'blocked', reason: 'decide' }),
    stage_while_blocked: b.planStatusSave(blocked, { stage: 'design', condition: 'blocked', reason: 'waiting' }),
    unblock: b.planStatusSave(blocked, { stage: 'in_build', condition: '', reason: 'waiting' }),
    suggest_back_unchanged_condition: b.planStatusSave(blocked, { stage: 'in_build', condition: 'blocked', reason: 'waiting' }),
    no_reason: b.planStatusSave(plain, { stage: 'in_build', condition: 'rework', reason: ' ' }),
    orphan_clear_no_stage: b.planStatusSave(orphan, { stage: '', condition: '', reason: 'old' }),
    orphan_keep_pick_stage: b.planStatusSave(orphan, { stage: 'design', condition: 'blocked', reason: 'old' }),
    orphan_unchanged: b.planStatusSave(orphan, { stage: '', condition: 'blocked', reason: 'old' }),
    plain_unchanged: b.planStatusSave(plain, { stage: 'in_build', condition: '', reason: '' }),
    plain_move: b.planStatusSave(plain, { stage: 'done', condition: '', reason: '' }),
  },
  filter: {
    kept: b.stageFilterPasses({ stage_filters: ['in_build', 'blocked'] }, 'blocked'),
    other: b.stageFilterPasses({ stage_filters: ['in_build'] }, 'blocked'),
    any: b.stageFilterPasses({}, ''),
  },
  tabs: {
    listed: b.inSavedView({ views: ['roadmap', 'all'] }, 'roadmap'),
    other: b.inSavedView({ views: ['all'] }, 'roadmap'),
  },
};
const shownBlocked = { id: 12, title: 'Queue export', summary: '', notes: '', spec_author: 'ada',
  status_label: 'blocked', trouble_reason: 'waiting', priority: 'normal', status_known: true,
  status: 'blocked', condition: 'blocked', condition_from: 'in_build' };
const plainBuild = { id: 7, title: 'Plain', summary: 'notes live here', notes: 'next step', spec_author: '',
  status_label: 'in build', trouble_reason: '', priority: 'high', status_known: true,
  status: 'in_build', condition: '', condition_from: '' };
const orphanBlocked = { id: 31, title: 'Legacy', summary: '', notes: '', spec_author: '',
  status_label: 'blocked', trouble_reason: 'old', priority: '', status_known: true,
  status: 'blocked', condition: 'blocked', condition_from: '' };
const unknown = { id: 55, title: 'Bad row', summary: '', notes: '', spec_author: '',
  status_label: "unknown status 'open'", trouble_reason: '', priority: '', status_known: false,
  status: null, condition: '', condition_from: '' };
out.search = {
  shown_stage: b.searchMatches(shownBlocked, 'in build'),
  shown_full: b.searchMatches(shownBlocked, 'in build · blocked'),
  stored_status: b.searchMatches(shownBlocked, 'blocked'),
  kept_title: b.searchMatches(shownBlocked, 'queue export'),
  kept_author: b.searchMatches(shownBlocked, 'ada'),
  kept_reason: b.searchMatches(shownBlocked, 'waiting'),
  kept_id: b.searchMatches(shownBlocked, '12'),
  kept_priority: b.searchMatches(shownBlocked, 'normal'),
  kept_summary: b.searchMatches(plainBuild, 'notes live'),
  kept_notes: b.searchMatches(plainBuild, 'next step'),
  plain_status: b.searchMatches(plainBuild, 'in build'),
  plain_miss: b.searchMatches(plainBuild, 'blocked'),
  orphan_stored: b.searchMatches(orphanBlocked, 'blocked'),
  orphan_no_stage: b.searchMatches(orphanBlocked, 'in build'),
  unknown_label: b.searchMatches(unknown, "unknown status 'open'"),
  unknown_not_stage: b.searchMatches(unknown, 'in build'),
  case_fold: b.searchMatches(shownBlocked, 'In Build'),
  empty: b.searchMatches(shownBlocked, ''),
  miss: b.searchMatches(shownBlocked, 'rework'),
};
const link = { href: 'https://github.com/robertvanstedum/personal-ai-agents/issues/41', label: '#41' };
out.github = {
  int_hash: b.githubFilterPasses({ github_issue: 41, github_link: link }, '#41'),
  str_hash: b.githubFilterPasses({ github_issue: '41', github_link: link }, '#41'),
  url_hash: b.githubFilterPasses({ github_issue: link.href, github_link: link }, '#41'),
  url_raw: b.githubFilterPasses({ github_issue: link.href, github_link: link }, 'issues/41'),
  text: b.githubFilterPasses({ github_issue: 'see thread', github_link: null }, 'thread'),
  other: b.githubFilterPasses({ github_issue: 42, github_link: { ...link, label: '#42' } }, '#41'),
  none: b.githubFilterPasses({ github_issue: null, github_link: null }, '#41'),
  empty_filter: b.githubFilterPasses({ github_issue: null, github_link: null }, ''),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def js(tmp_path_factory):
    if NODE is None:
        pytest.skip("node is not installed")
    folder = tmp_path_factory.mktemp("build_log_rules")
    shutil.copy(JS, folder / "rules.mjs")
    (folder / "run.mjs").write_text(SCRIPT)
    done = subprocess.run([NODE, str(folder / "run.mjs")], capture_output=True, text=True, timeout=30, cwd=folder)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_js_stage_and_label(js):
    assert js["stage"] == ["in_build", "", "in_build"]
    assert js["label"] == ["in build · blocked", "blocked", "in build"]
    assert js["stages"] == ["idea", "design", "backlog", "spec_ready", "in_build", "done", "deferred",
                            "cancelled", "superseded"]


def test_js_plans_keep_the_stage_and_never_default(js):
    p = js["plans"]
    assert p["stage_and_condition"] == {"to": "blocked", "stage": "spec_ready", "note": "decide"}
    assert p["stage_while_blocked"] == {"to": "blocked", "stage": "design", "note": "waiting"}
    assert p["unblock"] == {"to": "in_build", "stage": None, "note": None}
    assert p["suggest_back_unchanged_condition"] == {"unchanged": True}
    assert "reason" in p["no_reason"]["error"]
    assert "Choose a stage" in p["orphan_clear_no_stage"]["error"]
    assert p["orphan_keep_pick_stage"] == {"to": "blocked", "stage": "design", "note": "old"}
    assert p["orphan_unchanged"] == {"unchanged": True}
    assert p["plain_unchanged"] == {"unchanged": True}
    assert p["plain_move"] == {"to": "done", "stage": None, "note": None}


def _row(status="in_build", **more):
    from minimoi_portal.guild_ui.adapters.queue_reader import normalize
    return normalize({"id": 1, "status": status, **more})


def test_js_reads_the_tab_and_stage_rules_from_the_row(js):
    assert js["filter"] == {"kept": True, "other": False, "any": True}
    assert js["tabs"] == {"listed": True, "other": False}


def test_stage_filter_follows_the_condition_model():
    blocked, orphan, plain = _row("blocked", trouble_from="in_build"), _row("blocked"), _row()
    assert blocked["stage_filters"] == ["in_build", "blocked"]
    assert orphan["stage_filters"] == ["blocked"] and plain["stage_filters"] == ["in_build"]
    assert _row("mystery")["stage_filters"] == ["unknown"]


def test_views_use_the_held_stage():
    def views(*a, **k):
        return set(_row(*a, **k)["views"])
    blocked = views("blocked", trouble_from="in_build")
    assert {"progress", "trouble", "all"} <= blocked and "ready" not in blocked
    assert "progress" not in views("blocked") and "trouble" in views("blocked")
    assert "ready" in views("blocked", trouble_from="spec_ready")
    assert {"roadmap", "trouble"} <= views("rework", trouble_from="backlog")
    assert "progress" in views("in_build") and "roadmap" not in views("in_build")
    assert views("mystery") == {"next", "ready", "progress", "trouble", "roadmap", "unassigned", "all"}


def test_js_search_matches_the_shown_stage_and_the_stored_status(js):
    assert js["search"] == {
        "shown_stage": True, "shown_full": True, "stored_status": True,
        "kept_title": True, "kept_author": True, "kept_reason": True, "kept_id": True,
        "kept_priority": True, "kept_summary": True, "kept_notes": True,
        "plain_status": True, "plain_miss": False,
        "orphan_stored": True, "orphan_no_stage": False,
        "unknown_label": True, "unknown_not_stage": False,
        "case_fold": True, "empty": True, "miss": False,
    }
    page_js = (JS.parent / "build_log.js").read_text()
    assert "searchMatches(r, ui.q)" in page_js


def test_js_github_filter_matches_the_shown_label_and_the_raw_value(js):
    assert js["github"] == {"int_hash": True, "str_hash": True, "url_hash": True, "url_raw": True, "text": True,
                            "other": False, "none": False, "empty_filter": True}


def test_the_table_filters_github_through_the_rule():
    page_js = (JS.parent / "build_log.js").read_text()
    assert "githubFilterPasses(r, f.github)" in page_js


def test_view_tooltips_say_the_stage_counts_with_a_condition(staging):
    page = staging.owner().get("/guild-next/guild/build/log").get_data(as_text=True)
    assert "Stage design or in build, with or without a condition" in page
    assert "Stage spec ready, with or without a condition" in page


def test_the_drawer_uses_the_rules_and_never_disables_the_stage():
    page_js = (JS.parent / "build_log.js").read_text()
    assert "planStatusSave(" in page_js and "stageFilterPasses(" in page_js
    assert "const VIEWS" not in page_js and "VIEWS }" not in page_js.replace("VIEWS, ", "")
    assert "sel.disabled" not in page_js and "effectiveTo" not in page_js
    # "Suggest: back to" clears the condition as well as setting the stage.
    back = page_js[page_js.index("const back = e.target.closest('[data-bl-back]')"):]
    assert "cond.value = ''" in back[:400]
    # One Updated column; the old Age column is gone.
    assert "k: 'age'" not in page_js and page_js.count("label: 'Updated'") == 1
