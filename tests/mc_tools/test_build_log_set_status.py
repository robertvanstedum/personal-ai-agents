"""minimoi_build_log_set_status (GitHub issue 950, and part 2 of 882): Master Craftsman proposes one Build Log item as
cancelled, superseded or deferred, and the platform changes it only on the owner's yes that names the proposal's code.

Three layers, as the issue-change tool is tested: the registration (catalogue, policy, container, migration list), the
apply step on a real Build Log file, and the whole path from the tool call to the receipt. The whole path runs twice:
over the few rows it touches (no database), and on a real PostgreSQL when MC_BINDING_TEST_DSN names a disposable one.
"""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

from core.mc_tools import availability, build_log_status, catalogue, effects, policy, proposals as proposals_mod, trial
from core.mc_tools.proposals import ToolProposals, parse
from core.mc_tools.service import Caller, ToolService
from core.pending_actions import draft
from domains.guild import queue_store as qs
from minimoi_portal.guild_ui import mc_tools_wiring as wiring

from test_delegate_build import CONV, Db, LEDGER, NOTE_ID, NOW, POLICY
from test_tool_path_postgres import Base, DSN, MIGRATIONS, OWNER

ROOT = Path(__file__).resolve().parents[2]
TOOL = "minimoi_build_log_set_status"
NOTE = "Replaced by the single release checklist."
ITEM = {"id": 7, "spec_title": "A second release checklist", "status": "idea", "blocked_reason": None,
        "summary": "Keep a second checklist beside the first."}
OTHER = {"id": 8, "spec_title": "Untouched", "status": "backlog", "blocked_reason": None}


def queue_file(*items):
    folder = Path(tempfile.mkdtemp()) / "state" / "guild"
    folder.mkdir(parents=True)
    path = folder / "build_queue.json"
    path.write_bytes(qs.serialize(list(items or (ITEM, OTHER))))
    return path


def store_at(path):
    return qs.QueueStore(path, in_container=False, code_root=path.parent.parent.parent / "code")


def item(path, number=7):
    return next(i for i in json.loads(path.read_text()) if i["id"] == number)


def args(**over):
    return {"item_id": 7, "status": "cancelled", "note": NOTE, "revision": qs.content_digest(ITEM), **over}


def proposal(**over):
    """An approved proposal row, as ToolProposals hands it to the apply step."""
    payload = {**args(), "title": ITEM["spec_title"], "from_status": "idea", "environment": "dev", "agent": "mc-chat"}
    payload.update(over)
    return {"payload": payload, "operation_id": "0f8fad5b-d9cb-469f-a165-70867728950e", "code": "P-7K3M",
            "kind": "build_log_status"}


# ── the registration ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_schema_takes_only_the_three_statuses_a_note_and_the_revision_read():
    assert catalogue.validate(TOOL, args()) == args()
    for status in ("done", "idea", "blocked", "rework", "in_build", "backlog", "closed", ""):
        with pytest.raises(catalogue.ArgumentsRefused):
            catalogue.validate(TOOL, args(status=status))
    for bad in (args(note="no"), args(note="x" * 501), args(revision="abc"), args(item_id=0), args(item_id="7"),
                args(stage="idea"), {k: v for k, v in args().items() if k != "note"},
                {k: v for k, v in args().items() if k != "revision"}):
        with pytest.raises(catalogue.ArgumentsRefused):
            catalogue.validate(TOOL, bad)
    assert build_log_status.STATUSES == tuple(catalogue.TOOLS[TOOL]["parameters"]["properties"]["status"]["enum"])


def test_proposing_is_a_turn_capability_and_the_change_is_an_exact_approval_at_tier_3_only():
    assert catalogue.TOOLS[TOOL]["capability"] == "guild.build_log.propose_status"
    assert "guild.build_log.propose_status" in effects.PROPOSAL_CAPABILITIES
    assert "guild.build_log.set_status" in effects.EXACT_CAPABILITIES
    assert effects.CATALOGUE["guild.build_log.set_status"] == effects.CATALOGUE["issue.update"]
    assert effects.CATALOGUE["guild.build_log.propose_status"] == effects.CATALOGUE["issue.propose_update"]
    handler = policy.HANDLERS["build_log_status_v1"]
    assert (handler.tool, handler.capability, handler.tiers, handler.verify, handler.egress, handler.undo) == \
        (TOOL, "guild.build_log.set_status", frozenset({3}), "build_log_readback_v1", "none", None)
    assert proposals_mod.KINDS["build_log_status"] == "guild.build_log.set_status"
    assert "build_log_status" in proposals_mod.NAMED_ONLY_KINDS


def test_the_example_policy_has_the_rule_and_production_waits_for_the_owner():
    doc = json.loads((ROOT / "services/mc_operations/policy/mc-policy.example.json").read_text())
    row = next(r for r in doc["rules"] if r["handler"] == "build_log_status_v1")
    rule = policy._rule(row)
    assert (rule.tool, rule.tier, rule.capability) == (TOOL, 3, "guild.build_log.set_status")
    assert (row["approval"], row["egress"], row["verify"]) == ("exact", "none", "build_log_readback_v1")
    for lower in (1, 2):                                  # an edited file can't make it a standing or free action
        with pytest.raises(policy.PolicyInvalid):
            policy._rule({**row, "tier": lower, "approval": {1: "none", 2: "standing"}[lower]})
    # Production's policy is approved by its digest: the rule goes there only with the owner's own approval.
    prod = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())
    assert not [r for r in prod["rules"] if r["handler"] == "build_log_status_v1"
                or r["capability"].startswith("guild.build_log.set_status")]


def test_both_catalogues_the_plugin_the_container_and_the_house_list_it():
    plugin = ROOT / "services/mc_operations/plugins/minimoi-tools"
    assert (plugin / "tools.json").read_bytes() == (ROOT / "core/mc_tools/tools.json").read_bytes()
    manifest = json.loads((plugin / "openclaw.plugin.json").read_text())
    assert TOOL in manifest["contracts"]["tools"]
    assert manifest["configSchema"]["properties"]["tools"]["maxItems"] == len(manifest["contracts"]["tools"])
    config = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
    assert TOOL in config["plugins"]["entries"]["minimoi-tools"]["config"]["tools"]
    assert TOOL in config["agents"]["entries"]["mc-chat"]["tools"]["alsoAllow"]
    house = json.loads((ROOT / "domains/guild/manifest.json").read_text())
    assert [c["mc_tool"] for c in house["capabilities"] if c["id"] == "guild.build_log.set_status"] == [TOOL]


def test_it_is_a_proposal_everywhere_a_proposal_is_listed():
    from core.mc_tools import read_only
    from minimoi_portal.guild_ui.mc import turn_steps
    assert TOOL in draft.MC_PROPOSAL and TOOL in trial.ACTION_TOOLS and TOOL not in read_only.READ_TOOLS
    assert turn_steps.LABELS[TOOL] == "Proposed a Build Log status change"


def test_the_tool_text_says_what_the_path_does():
    text = catalogue.TOOLS[TOOL]["description"]
    for claim in ("cancelled, superseded or deferred", "the revision you read", "yes P-XXXX", "kept on the item as a comment",
                  "No other status can be set here", "nothing is deleted"):
        assert claim in text, claim


def test_the_migration_adds_the_one_kind_and_the_production_run_lists_it():
    sql = (ROOT / "core/mc_tools/sql/024_build_log_status.sql").read_text()
    earlier = (ROOT / "core/mc_tools/sql/020_issue_create_update.sql").read_text()
    kinds = lambda text: set(__import__("re").findall(r"'([a-z_]+)'", text.split("CHECK", 1)[1]))  # noqa: E731
    assert kinds(sql) == kinds(earlier) | {"build_log_status"}
    assert kinds(sql) >= set(proposals_mod.KINDS) | {"guest_reject_batch"}
    listed = [line.strip() for line in (ROOT / "scripts/operations/mc_prod_db_migrate.sh").read_text().splitlines()]
    assert listed.index("core/mc_tools/sql/024_build_log_status.sql") > listed.index("core/mc_tools/sql/020_issue_create_update.sql")


def test_it_is_off_where_the_live_build_log_is_not_wired():
    off = ToolService(lambda: None, principal="robert", environment="dev", show=lambda *a: True, read_shown=lambda *a: None)
    caller = Caller("k", "mc-chat", "r", "call-1", None, TOOL, SimpleNamespace(tier=3, max_operations_per_turn=5))
    assert off._build_log_set_status(args(), caller, None)["code"] == "tool_unavailable"
    reasons = availability.snapshot(off, catalogue.TOOLS, catalogue.TOOLS)[TOOL]
    assert reasons["state"] == "disabled" and {"layer": "portal", "reason": "build_log_unavailable"} in reasons["reasons"]
    on = ToolService(lambda: None, principal="robert", environment="dev", show=lambda *a: True, read_shown=lambda *a: None,
                     build_log=store_at(queue_file()))
    assert availability.snapshot(on, catalogue.TOOLS, catalogue.TOOLS)[TOOL]["state"] == "enabled"
    no_card = ToolService(lambda: None, principal="robert", environment="dev", build_log=store_at(queue_file()))
    assert {"layer": "portal", "reason": "proposal_display_unavailable"} in \
        availability.snapshot(no_card, catalogue.TOOLS, catalogue.TOOLS)[TOOL]["reasons"]
    # The portal's wiring: no live queue path, no applier, so the yes handler refuses the kind and changes nothing.
    with mock.patch.object(wiring, "build_log_store", lambda environ: None):
        assert wiring.build_log_status_setter({}, {"principal": "robert"}) is None
    path = queue_file()
    with mock.patch.object(wiring, "build_log_store", lambda environ: store_at(path)):
        setter = wiring.build_log_status_setter({}, {"principal": "robert"})
    assert setter(proposal())[0] == "set" and item(path)["status"] == "cancelled"


# ── the apply step, on a real Build Log file ─────────────────────────────────────────────────────────────────────

def test_an_approved_change_is_saved_once_read_back_and_the_note_is_kept_as_a_comment():
    path = queue_file()
    apply = build_log_status.applier(store_at(path), principal="robert")
    state, detail = apply(proposal())
    assert state == "set" and detail["note_kept"] is True and detail["from_status"] == "idea" and detail["store_receipt"]
    kept = item(path)
    assert kept["status"] == "cancelled" and kept["spec_title"] == ITEM["spec_title"] and kept["summary"] == ITEM["summary"]
    [comment] = kept["comments"]
    assert comment["via"] == "mc" and comment["by"] == "robert"
    assert comment["text"] == ("Status set to cancelled (was idea), proposed by Master Craftsman and approved by the owner "
                               f"as proposal P-7K3M. Note: {NOTE}")
    assert item(path, 8) == OTHER                                              # no other item is touched
    journal = store_at(path).item_journal(7)
    assert [(e["op"], e["via"]) for e in journal] == [("status", "mc"), ("comment", "mc")]
    assert qs.content_digest(kept) == qs.content_digest(ITEM)                  # its words are as they were


def test_the_same_approval_applied_again_writes_nothing_more():
    path = queue_file()
    apply = build_log_status.applier(store_at(path), principal="robert")
    assert apply(proposal())[0] == "set"
    before = path.read_bytes()
    state, detail = apply(proposal())                       # the card said "idea"; the item is cancelled now
    assert (state, detail["reason"]) == ("refused", "item_changed") and path.read_bytes() == before
    assert len(item(path)["comments"]) == 1


@pytest.mark.parametrize("change, reason", [
    (lambda i: i.update(summary="Rewritten since MC read it."), "item_changed"),      # its words changed
    (lambda i: i.update(spec_title="Another title"), "item_changed"),                 # the card's title is stale
    (lambda i: i.update(status="in_build"), "item_changed"),                          # the card's status is stale
    (lambda i: i.update(id=70), "no_such_item"),
])
def test_an_item_that_is_not_the_one_on_the_card_is_refused_and_nothing_changes(change, reason):
    changed = dict(ITEM)
    change(changed)
    path = queue_file(changed, OTHER)
    before = path.read_bytes()
    state, detail = build_log_status.applier(store_at(path), principal="robert")(proposal())
    assert (state, detail["reason"]) == ("refused", reason) and path.read_bytes() == before
    assert reason in build_log_status.REFUSALS


def test_a_status_outside_the_three_is_refused_even_from_a_stored_row():
    path = queue_file()
    before = path.read_bytes()
    for status in ("done", "idea", "blocked", "in_build"):
        state, detail = build_log_status.applier(store_at(path), principal="robert")(proposal(status=status))
        assert (state, detail["reason"]) == ("refused", "status_not_allowed")
    assert path.read_bytes() == before


def test_a_change_between_the_check_and_the_save_is_a_conflict_not_an_overwrite():
    path = queue_file()
    store = store_at(path)
    real = store.save_status

    def raced(*a, **kw):                                    # the owner ranks the item just before MC's save lands
        ranked = [dict(i, rank=3) if i["id"] == 7 else i for i in json.loads(path.read_text())]
        path.write_bytes(qs.serialize(ranked))
        return real(*a, **kw)
    store.save_status = raced
    state, detail = build_log_status.applier(store, principal="robert")(proposal())
    assert (state, detail["reason"], detail["result"]) == ("refused", "item_changed", qs.CONFLICT)
    assert item(path)["status"] == "idea" and item(path)["rank"] == 3


@pytest.mark.parametrize("fault", ["raises", "uncertain", "read_back_fails", "read_back_differs"])
def test_a_save_whose_outcome_cannot_be_confirmed_is_unknown_and_is_not_tried_again(fault):
    path = queue_file()
    store, calls = store_at(path), []
    real_save, real_read = store.save_status, store.read_items

    def save(*a, **kw):
        calls.append(kw["idempotency_key"])
        if fault == "raises":
            raise OSError("disk")
        if fault == "uncertain":
            return qs.SaveResult(qs.UNCERTAIN, item_id=7, op="status")
        saved = real_save(*a, **kw)
        if fault == "read_back_fails":
            store.read_items = mock.Mock(side_effect=qs.QueueUnavailable("gone"))
        if fault == "read_back_differs":
            store.read_items = lambda: [dict(i, status="idea") for i in real_read()]
        return saved
    store.save_status = save
    store.add_comment = mock.Mock()
    state, _ = build_log_status.applier(store, principal="robert")(proposal())
    assert state == "unknown" and calls == ["0f8fad5bd9cb469fa16570867728950e-status"]      # one save, never a second
    store.add_comment.assert_not_called()


@pytest.mark.parametrize("result, reason", [(qs.BUSY, "build_log_busy"), (qs.REFUSED, "build_log_refused"),
                                             (qs.FAILED, "build_log_refused"), (qs.UNCHANGED, "already_that_status"),
                                             (qs.NOT_FOUND, "no_such_item")])
def test_a_save_the_store_did_not_make_is_refused_with_its_reason(result, reason):
    path = queue_file()
    store = store_at(path)
    store.save_status = lambda *a, **kw: qs.SaveResult(result, item_id=7, op="status")
    before = path.read_bytes()
    assert build_log_status.applier(store, principal="robert")(proposal()) == ("refused", {"reason": reason, "result": result})
    assert path.read_bytes() == before


def test_a_build_log_that_cannot_be_read_is_refused_before_any_save():
    store = store_at(queue_file())
    store.read_items = mock.Mock(side_effect=qs.QueueUnavailable("gone"))
    store.save_status = mock.Mock()
    assert build_log_status.applier(store, principal="robert")(proposal()) == ("refused", {"reason": "build_log_unreadable"})
    store.save_status.assert_not_called()


def test_a_note_that_cannot_be_kept_does_not_undo_or_hide_the_status_change():
    path = queue_file()
    store = store_at(path)
    store.add_comment = mock.Mock(side_effect=OSError("disk"))
    state, detail = build_log_status.applier(store, principal="robert")(proposal())
    assert state == "set" and detail["note_kept"] is False and item(path)["status"] == "cancelled"


# ── the whole path, over the rows it touches ─────────────────────────────────────────────────────────────────────

class World:
    """MC's tool service and the owner's yes/no handler over the same rows and the same Build Log file."""

    def __init__(self, *items, isolated=True):
        self.db, self.page, self.path = Db(), {}, queue_file(*items)
        self.finished, self.unknown = [], []
        self.store = store_at(self.path)
        self.service = ToolService(lambda: self.db, principal="robert", environment="dev", isolated_runtime=isolated,
                                   show=self.show, read_shown=lambda conv, key: self.page.get((conv, key)),
                                   build_log=self.store)
        b = SimpleNamespace(conversation_id=CONV, note_request_id=NOTE_ID, ledger_id=LEDGER, generation=1,
                            policy_version=POLICY)
        self.service._bind = lambda conn, caller: b
        self.service._pending_elsewhere = lambda conn, conversation_id: None
        self.apply = build_log_status.applier(self.store, principal="robert")
        self.applied = []
        self.proposals = self.handler(self.run)
        self.now = NOW + timedelta(minutes=1)

    def handler(self, setter):
        return ToolProposals(lambda: self.db, principal="robert", environment="dev", set_build_log_status=setter,
                             clock=lambda cur: self.now, read_shown=lambda conv, key: self.page.get((conv, key)),
                             policy=SimpleNamespace(current=lambda: (SimpleNamespace(version=POLICY), None)))

    def run(self, p):
        self.applied.append(p)
        return self.apply(p)

    def show(self, conversation_id, key, text):
        self.page[(conversation_id, key)] = {"text": text, "who": "guild_platform", "created_at": NOW}
        return True

    def propose(self, **over):
        caller = Caller("k", "mc-chat", "r", "call-1", None, TOOL, SimpleNamespace(tier=3, max_operations_per_turn=5))
        effect = SimpleNamespace(finish=lambda conn, kind, outcome, verified: {"receipt_id": "rc-1"})
        with mock.patch("core.mc_tools.effects.begin_turn_effect", lambda conn, b, req, worker: effect):
            return self.service._build_log_set_status(catalogue.validate(TOOL, args(**over)), caller, None)

    def card(self):
        [note] = self.page.values()
        return note["text"]

    def say(self, text, turn="n-yes"):
        kind, code = parse(text)

        def finish(conn, kind, outcome, verified):
            self.finished.append((kind, outcome, verified))
            return {"receipt_id": "rc-2"}
        effect = SimpleNamespace(operation_id=str(self.db.proposal["operation_id"]), finish=finish,
                                 unknown=lambda conn: self.unknown.append(True))
        state = "unknown" if self.unknown else "verified" if self.finished and self.finished[-1][2] else "failed"
        with mock.patch("core.mc_tools.effects.issue_exact", lambda conn, **kw: self.__setattr__("granted", kw)), \
                mock.patch("core.mc_tools.effects.prepare_exact", lambda conn, context, intent: None), \
                mock.patch("core.mc_tools.effects.RECEIPTS", SimpleNamespace(read=lambda *a: {"state": state})), \
                mock.patch("core.mc_tools.effects.dispatch_exact", lambda conn, context, intent, worker: effect):
            return self.proposals.handle(kind, conversation=CONV, turn_key=turn, code=code)


def test_the_card_names_the_item_its_title_its_status_the_new_status_and_the_note_word_for_word():
    w = World()
    r = w.propose()
    assert (r["status"], r["code"]) == ("needs_confirmation", "proposed"), r
    code, card = r["data"]["code"], w.card()
    words = ("Change the status of Build Log item #7?\nTitle: A second release checklist\nStatus now: idea\n"
             f"New status: cancelled\nNote: {NOTE}")
    assert words in card and w.db.proposal["shown_text"] == words
    assert f"Reply “yes {code}” to make this change, or “no”" in card
    assert "A Build Log status change always needs its code: a plain “yes” changes nothing." in card
    assert "as your next message" not in card                        # a plain yes is never offered
    assert f"by replying “yes {code}”" in r["message"] and words in r["message"]
    p = w.db.proposal
    assert p["kind"] == "build_log_status" and p["payload"] == {
        "item_id": 7, "status": "cancelled", "note": NOTE, "revision": qs.content_digest(ITEM),
        "title": "A second release checklist", "from_status": "idea", "environment": "dev", "agent": "mc-chat"}
    assert item(w.path) == ITEM                                      # proposing changes nothing


def test_the_title_and_status_on_the_card_are_the_stored_ones_never_the_models():
    w = World(dict(ITEM, status="backlog", spec_title="What the file says"), OTHER)
    w.propose(revision=qs.content_digest(dict(ITEM, spec_title="What the file says")), status="deferred")
    assert "Title: What the file says\nStatus now: backlog\nNew status: deferred" in w.card()


def test_nothing_is_applied_before_approval():
    w = World()
    w.propose()
    assert w.applied == [] and item(w.path) == ITEM and w.db.proposal["state"] == "pending"
    assert parse("what does superseded mean again?") is None          # an ordinary message is not an answer to the card


def test_a_plain_yes_changes_nothing_and_a_yes_with_the_code_changes_it_once():
    w = World()
    code = w.propose()["data"]["code"]
    for plain in ("yes", "ok", "go ahead", "confirm", "approve", "ja"):
        said = w.say(plain)
        assert said["operation"]["state"] == "needs_code" and said["operation"]["proposal"] == code, plain
        assert said["reply"] == ("A Build Log status change is made only when you name its code. Reply “yes "
                                 f"{code}” to approve proposal {code} (it is shown above), or “no” to drop it. "
                                 "Nothing was done.")
    assert w.applied == [] and item(w.path) == ITEM and w.db.proposal["state"] == "pending" and not hasattr(w, "granted")
    said = w.say(f"yes {code}")
    assert said["operation"]["state"] == "verified" and said["operation"]["item_id"] == 7
    assert said["reply"] == ("Build Log #7 is now cancelled (it was idea), verified by read-back. The note is on the item "
                             "as a comment.")
    assert item(w.path)["status"] == "cancelled" and len(item(w.path)["comments"]) == 1
    # The exact, one-time approval is for this proposal's request: the item, status, note and revision are in it.
    p = w.db.proposal
    assert w.granted["proposal_id"] == p["proposal_id"] and w.granted["policy_version"] == POLICY
    assert w.granted["req"].operation == "guild.build_log.set_status" and w.granted["req"].arguments == p["payload"]
    assert w.granted["execution_deadline"] - w.now == timedelta(minutes=5)
    [(kind, outcome, verified)] = w.finished
    assert kind == "build_log_status" and verified is True
    assert {k: outcome[k] for k in ("state", "item_id", "status", "note_kept")} == \
        {"state": "set", "item_id": 7, "status": "cancelled", "note_kept": True}
    assert NOTE not in json.dumps(outcome)                           # the receipt's evidence carries no free text
    before = w.path.read_bytes()
    again = w.say(f"yes {code}")                                     # the same yes retried: reported, never run again
    assert again["operation"].get("repeated") and "nothing new was done" in again["reply"]
    assert len(w.applied) == 1 and len(w.finished) == 1 and w.path.read_bytes() == before


def test_a_yes_with_another_code_approves_nothing():
    w = World()
    code = w.propose()["data"]["code"]
    other = "P-" + ("2222" if code != "P-2222" else "3333")
    assert w.say(f"yes {other}")["operation"]["state"] == "nothing_pending"
    assert w.applied == [] and item(w.path) == ITEM


def test_a_runtime_that_is_not_isolated_or_a_tainted_turn_still_needs_the_code():
    w = World(isolated=False)
    code = w.propose()["data"]["code"]
    assert w.db.proposal["untrusted_input"] is True
    assert w.say("yes")["operation"]["state"] == "needs_code" and w.applied == []
    assert w.say(f"yes {code}")["operation"]["state"] == "verified"


def test_an_item_changed_after_the_card_is_refused_at_the_yes_and_nothing_changes():
    w = World()
    code = w.propose()["data"]["code"]
    changed = [dict(ITEM, summary="The owner rewrote this after the card."), OTHER]
    w.path.write_bytes(qs.serialize(changed))
    said = w.say(f"yes {code}")
    assert (said["operation"]["state"], said["operation"]["code"]) == ("failed", "item_changed")
    assert "Build Log #7 was not changed: the item changed after the card was made" in said["reply"]
    assert "Nothing was saved" in said["reply"]
    assert json.loads(w.path.read_text()) == changed
    [(kind, outcome, verified)] = w.finished
    assert verified is False and outcome["state"] == "refused" and outcome["reason"] == "item_changed"


def test_a_revision_that_is_not_the_current_one_proposes_nothing():
    w = World()
    r = w.propose(revision="0" * 64)
    assert (r["status"], r["code"]) == ("refused", "item_changed_since_read")
    assert w.db.proposal is None and w.page == {} and item(w.path) == ITEM


def test_an_unknown_item_or_one_that_already_has_the_status_proposes_nothing():
    w = World()
    assert w.propose(item_id=99)["code"] == "item_not_found"
    w = World(dict(ITEM, status="cancelled"), OTHER)
    assert w.propose()["code"] == "already_that_status"
    w = World()
    w.store.read_items = mock.Mock(side_effect=qs.QueueUnavailable("gone"))
    assert w.propose()["code"] == "build_log_unreadable"
    assert w.db.proposal is None and w.page == {}


def test_an_item_removed_after_the_card_is_refused_at_the_yes():
    w = World()
    code = w.propose()["data"]["code"]
    w.path.write_bytes(qs.serialize([OTHER]))
    said = w.say(f"yes {code}")
    assert (said["operation"]["state"], said["operation"]["code"]) == ("failed", "no_such_item")


def test_a_store_failure_is_unknown_says_so_and_is_never_tried_again():
    w = World()
    code = w.propose()["data"]["code"]
    calls = []

    def broken(p):
        calls.append(p)
        raise OSError("disk")
    w.proposals = w.handler(broken)
    said = w.say(f"yes {code}")
    assert said["operation"]["state"] == "unknown" and "cannot confirm it was made" in said["reply"]
    assert "Do not ask again yet" in said["reply"]
    assert w.unknown == [True] and w.finished == []
    again = w.say(f"yes {code}")
    assert again["operation"]["state"] == "unknown" and again["operation"].get("repeated") and len(calls) == 1
    w = World()
    code = w.propose()["data"]["code"]
    w.proposals = w.handler(lambda p: ("unknown", {}))
    assert w.say(f"yes {code}")["operation"]["state"] == "unknown" and w.unknown == [True] and w.finished == []


def test_without_the_build_log_the_yes_refuses_the_kind_and_changes_nothing():
    w = World()
    code = w.propose()["data"]["code"]
    w.proposals = w.handler(None)
    said = w.say(f"yes {code}")
    assert (said["operation"]["state"], said["operation"]["code"]) == ("refused", "kind_off")
    assert item(w.path) == ITEM and not hasattr(w, "granted")


def test_an_expired_or_policy_changed_proposal_changes_nothing():
    w = World()
    code = w.propose()["data"]["code"]
    w.now = w.db.proposal["expires_at"]
    assert w.say(f"yes {code}")["operation"]["state"] == "expired" and w.applied == [] and item(w.path) == ITEM
    w = World()
    code = w.propose()["data"]["code"]
    w.proposals.policy = SimpleNamespace(current=lambda: (SimpleNamespace(version="mc-policy:other:" + "1" * 64), None))
    assert w.say(f"yes {code}")["operation"]["code"] == "policy_changed" and w.applied == [] and item(w.path) == ITEM


def test_only_one_proposal_per_turn():
    w = World()
    assert w.propose()["status"] == "needs_confirmation"
    assert w.propose(status="deferred")["code"] == "one_proposal_per_turn"


def test_a_note_that_was_not_kept_is_said_plainly_with_the_status_still_verified():
    w = World()
    code = w.propose()["data"]["code"]
    w.store.add_comment = mock.Mock(side_effect=OSError("disk"))
    said = w.say(f"yes {code}")
    assert said["operation"]["state"] == "verified" and said["operation"]["note_kept"] is False
    assert "The note could NOT be added to the item as a comment" in said["reply"]


# ── the whole path, on a real PostgreSQL ─────────────────────────────────────────────────────────────────────────

@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class BuildLogStatusPostgres(Base, unittest.TestCase):
    migrations = (*MIGRATIONS, "core/mc_tools/sql/024_build_log_status.sql")

    @classmethod
    def tearDownClass(cls):
        # Migration 020 validates every row when the next class applies it again, and it does not know this kind.
        with cls.connect() as conn, conn.cursor() as cur:
            cur.execute("TRUNCATE guild.mc_tool_proposals CASCADE")
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.path = queue_file()
        self.store = store_at(self.path)
        self.service.build_log = self.store

    def props(self, store=None):
        return ToolProposals(self.connect, policy=self.policy, principal=OWNER, environment="dev",
                             read_shown=self.read_shown,
                             set_build_log_status=build_log_status.applier(store or self.store, principal=OWNER))

    def test_proposed_shown_approved_with_the_code_applied_once_with_receipts(self):
        r = self.call(TOOL, args())
        self.assertEqual((r["status"], r["code"]), ("needs_confirmation", "proposed"))
        code = r["data"]["code"]
        self.assertIn("Change the status of Build Log item #7?\nTitle: A second release checklist\nStatus now: idea\n"
                      f"New status: cancelled\nNote: {NOTE}", self.shown[-1][2])
        self.assertEqual(self.one("SELECT kind, state FROM guild.mc_tool_proposals"), ("build_log_status", "pending"))
        self.assertEqual(item(self.path), ITEM)
        plain = self.say(self.props(), "yes", "note-yes")
        self.assertEqual(plain["operation"]["state"], "needs_code")
        self.assertEqual(item(self.path), ITEM)
        self.assertEqual([x[:2] for x in self.receipts()], [("guild.build_log.propose_status", "verified")])
        done = self.say(self.props(), f"yes {code}", "note-yes-code")
        self.assertEqual(done["operation"]["state"], "verified")
        self.assertIn("Build Log #7 is now cancelled (it was idea), verified by read-back.", done["reply"])
        self.assertEqual(item(self.path)["status"], "cancelled")
        self.assertEqual([x[:2] for x in self.receipts()],
                         [("guild.build_log.propose_status", "verified"), ("guild.build_log.set_status", "verified")])
        before, grants = self.path.read_bytes(), self.one("SELECT count(*) FROM guild.mc_action_grants")[0]
        again = self.say(self.props(), f"yes {code}", "note-yes-code")
        self.assertTrue(again["operation"].get("repeated"))
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.receipts()), 2)
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_action_grants")[0], grants)

    def test_a_no_drops_the_proposal_and_a_later_yes_with_its_code_finds_nothing(self):
        code = self.call(TOOL, args())["data"]["code"]
        self.assertEqual(self.say(self.props(), "no", "note-no")["operation"]["state"], "cancelled")
        self.assertEqual(self.say(self.props(), f"yes {code}", "note-yes")["operation"]["state"], "nothing_pending")
        self.assertEqual(item(self.path), ITEM)
        self.assertEqual([x[:2] for x in self.receipts()], [("guild.build_log.propose_status", "verified")])

    def test_an_item_changed_after_the_card_ends_failed_and_a_store_fault_ends_unknown(self):
        code = self.call(TOOL, args())["data"]["code"]
        self.path.write_bytes(qs.serialize([dict(ITEM, summary="Rewritten."), OTHER]))
        said = self.say(self.props(), f"yes {code}", "note-yes")
        self.assertEqual((said["operation"]["state"], said["operation"]["code"]), ("failed", "item_changed"))
        self.assertEqual(self.receipts()[-1][:2], ("guild.build_log.set_status", "failed"))
        self.assertEqual(item(self.path)["status"], "idea")
        self.next_turn("note-2")
        self.path.write_bytes(qs.serialize([ITEM, OTHER]))
        code = self.call(TOOL, args(status="deferred"))["data"]["code"]
        broken = store_at(self.path)
        broken.save_status = mock.Mock(side_effect=OSError("disk"))
        said = self.say(self.props(broken), f"yes {code}", "note-yes-2")
        self.assertEqual(said["operation"]["state"], "unknown")
        self.assertEqual(self.receipts()[-1][:2], ("guild.build_log.set_status", "unknown"))
        again = self.say(self.props(broken), f"yes {code}", "note-yes-2")
        self.assertTrue(again["operation"].get("repeated"))
        broken.save_status.assert_called_once()
        self.assertEqual(item(self.path)["status"], "idea")

    def test_the_schema_and_the_policy_refuse_what_they_should(self):
        self.assertEqual(self.call(TOOL, args(status="done"))["status"], "refused")
        self.assertEqual(self.call(TOOL, args(item_id=99))["code"], "item_not_found")
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_proposals")[0], 0)
        self.install_policy("test-2", lambda doc: doc["rules"].__setitem__(
            slice(None), [r for r in doc["rules"] if r["handler"] != "build_log_status_v1"]))
        self.assertEqual(self.call(TOOL, args())["status"], "refused")       # a policy without the rule (production's)
        self.assertEqual(self.one("SELECT count(*) FROM guild.mc_tool_proposals")[0], 0)

    def test_migration_024_put_the_kind_in_the_database_s_list(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT pg_get_constraintdef(oid) FROM pg_constraint
                WHERE conname='mc_tool_proposals_kind_check'""")
            self.assertIn("build_log_status", cur.fetchone()[0])
