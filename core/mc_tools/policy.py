"""MC's tool policy v0: a strict declarative file over code-owned handlers and floors (spec v1.2 §8.1–8.3).

The policy file is operator-installed (never in a model's reach) and names, for each enabled capability, a
code-owned handler ID; it never contains import paths, commands, file destinations or URLs. A separate host-installed
authority record ties the file's revision and digest to Robert's approval: editing a row approves nothing, and a file
without a matching record enables nothing. The loader refuses duplicate keys, unknown fields, unknown handlers,
mismatched verifiers or egress, and any tier the handler's code floor does not allow, so a guest decision, an access
change, a public write or delegated work can never become tier 1 or 2 by an edit. An invalid or missing policy
disables every tool with a visible diagnostic; there is no permissive fallback.

``CompiledPolicy.version`` ("mc-policy:<revision>:<sha256>") is the ActionContext / C07 policy version, so a policy
swap makes every grant issued under the previous one unusable, and its activation revokes live turns' admission.

Operator use:  python -m core.mc_tools.policy digest <policy.json>
               python -m core.mc_tools.policy check <policy.json> <authority.json>
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
from dataclasses import dataclass

from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import CARD_CAPABILITY

from . import catalogue

SCHEMA = "mc-policy/1"
AUTHORITY_SCHEMA = "mc-policy-authority/1"
_REVISION = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_RULE_FIELDS = {"capability", "version", "actors", "origins", "tier", "approval", "source_requirement", "handler",
                "verify", "undo", "egress", "max_operations_per_turn"}
_APPROVAL_FOR_TIER = {1: "none", 2: "standing", 3: "exact"}


@dataclass(frozen=True)
class Handler:
    """What code implements, and the least authority its consequence allows (the floor)."""
    tool: str
    capability: str
    tiers: frozenset
    verify: str | None
    egress: str
    undo: str | None = None


# Code-owned. A capability that decides about a guest, changes access, writes publicly or starts paid/delegated work
# is tier 3 only: an exact owner approval for each effect (spec §8.1 floors, §8.2 placement).
HANDLERS = {
    # INIT-2026-0036 Language. No installed rule. Development injection only.
    "tutor_read_v1": Handler("minimoi_tutor_read", "tutor.read", frozenset({1}), None, "none"),
    "tutor_save_v1": Handler("minimoi_tutor_save", "tutor.save", frozenset({2}), "tutor_receipt_v1", "none"),
    "curator_save_v1": Handler("minimoi_curator_save", "library.link.save", frozenset({2}), "library_receipt_v1", "none"),
    "work_read_v1": Handler("minimoi_work_read", "work.artifact.read", frozenset({1}), None, "none"),
    "repository_read_v1": Handler("minimoi_repository_read", "team.repository.read", frozenset({1}), None, "none"),
    "repository_save_v1": Handler("minimoi_repository_save", "team.repository.save", frozenset({2}), "repository_readback_v1", "none"),
    "planning_read_v1": Handler("minimoi_planning_read", "planning.initiative.read", frozenset({1}), None, "none"),
    "planning_write_v1": Handler("minimoi_planning_write", "planning.initiative.write", frozenset({2}), "planning_repository_readback_v1", "none"),
    "initiative_read_v1": Handler("minimoi_initiative_read", "professional.initiative.read", frozenset({1}), None, "none"),
    "work_save_v1": Handler("minimoi_work_save", "work.artifact.save", frozenset({2}), "work_artifact_readback_v1", "none"),
    "recall_v1": Handler("minimoi_recall", "mc.records.read", frozenset({1}), None, "none"),
    "agent_contact_v1": Handler("minimoi_agent_contact", "agent.contact.existing", frozenset({2}), "native_agent_receipt_v1", "none"),
    "agent_status_v1": Handler("minimoi_agent_status", "agent.contact.status", frozenset({1}), None, "none"),
    "agent_watch_v1": Handler("minimoi_agent_watch", "agent.watch", frozenset({2}), "native_notice_readback_v1", "none"),
    # Robert's own kept note, word for word, handed in his turn to his own agents through the request ledger (the front
    # door, agent_ask.AskService); the agents treat a request as data, never as authority. No model text is sent.
    "agent_ask_v1": Handler("minimoi_agent_ask", "agent.ask.owner_note", frozenset({2}), "agent_request_readback_v1",
                            "none"),
    # MC's own words on a work thread the owner opened and MC leads (specs/mm13-path2.md section 4). A write, tier 2, so any
    # place that admits only reads, such as a voice lookup, refuses it.
    "thread_ask_v1": Handler("minimoi_thread_ask", "agent.ask.own_words", frozenset({2}), "agent_request_readback_v1", "none"),
    # MC raises something to the owner with a level (section 9). The record is written here; the portal's own program sends
    # a fixed line to the owner's phone, so the egress is his Telegram although no words of MC's go there.
    "escalate_v1": Handler("minimoi_escalate", "owner.escalate", frozenset({2}), "escalation_readback_v1", "telegram_owner"),
    # An idea on the Build Log (MC front door spec §4.1): his note kept whole, MC's take apart from it. Builds nothing.
    # A typed review or analysis request (spec §4.2): server-built from the item and his note; it can never carry a build.
    "agent_request_v1": Handler("minimoi_agent_request", "agent.request.typed", frozenset({2}), "agent_request_readback_v1", "none"),
    "agent_request_withdraw_v1": Handler("minimoi_agent_request_withdraw", "agent.request.withdraw", frozenset({2}), "agent_request_readback_v1", "none"),
    "build_log_search_v1": Handler("minimoi_build_log_search", "guild.build_log.search", frozenset({1}), None, "none"),
    "build_log_add_to_v1": Handler("minimoi_build_log_add_to", "guild.build_log.add_to", frozenset({2}), "build_log_readback_v1", "none"),
    "build_log_add_v1": Handler("minimoi_build_log_add", "guild.build_log.add", frozenset({2}), "build_log_readback_v1", "none"),
    # GitHub issue 950: one Build Log item to cancelled, superseded or deferred. It takes an item out of the working views,
    # so it is tier 3 only: the owner's yes naming the proposal's code, for the exact item, status and note he was shown.
    "build_log_status_v1": Handler("minimoi_build_log_set_status", "guild.build_log.set_status", frozenset({3}),
                                   "build_log_readback_v1", "none"),
    "career_trial_v1": Handler("minimoi_career_trial", "host.career.synthetic", frozenset({2}), "host_artifact_readback_v1", "none"),
    "working_write_v1": Handler("minimoi_working_write", "host.artifacts.create", frozenset({2}), "host_artifact_readback_v1", "none"),
    "conversation_export_v1": Handler("minimoi_conversation_export", "host.conversation.export", frozenset({2}), "host_artifact_readback_v1", "none"),
    "artifact_recover_v1": Handler("minimoi_artifact_recover", "host.artifacts.recover", frozenset({1}), None, "none"),
    "host_read_v1": Handler("minimoi_host_read", "host.files.read", frozenset({1}), None, "none"),
    "host_list_v1": Handler("minimoi_host_list", "host.files.list", frozenset({1}), None, "none"),
    "host_health_v1": Handler("minimoi_host_health", "host.health", frozenset({1}), None, "none"),
    "guest_list_v1": Handler("minimoi_guest_requests", "guest.list", frozenset({1}), None, "none"),
    "house_describe_v1": Handler("minimoi_describe_house", "house.describe", frozenset({1}), None, "none"),
    "house_describe_domain_v1": Handler("minimoi_describe_domain", "house.describe_domain", frozenset({1}), None,
                                        "none"),
    "gap_record_v1": Handler("minimoi_record_gap", "work.record_gap", frozenset({2}), "register_readback_v1", "none",
                             "register_withdraw_v1"),
    # MC's build update for CoS (CoS 1.2 spec section 4.4): the chased part of guild-build's activity record, written
    # by code as MC's seat, read back by digest. Private, no egress, nothing granted by it.
    "publish_update_v1": Handler("minimoi_publish_update", "guild.build.publish_update", frozenset({2}),
                                 "activity_readback_v1", "none"),
    "gap_withdraw_v1": Handler("minimoi_withdraw_gap", "work.withdraw_gap", frozenset({2}), "register_readback_v1",
                               "none"),
    "github_read_v1": Handler("minimoi_github_issues", "github.issues.read", frozenset({1}), None, "github_read"),
    # #543: any GET under the one repository (workflow runs, jobs, deployments...), refusing secret-bearing paths.
    "github_get_v1": Handler("minimoi_github_get", "github.repo.read", frozenset({1}), None, "github_read"),
    # #584: one public HTTPS page, fetched by the mc-fetch container (every hop's resolved address checked; private,
    # loopback, link-local/metadata and CGNAT refused). Read-only, but public text: the turn and conversation are tainted.
    "web_fetch_v1": Handler("minimoi_web_fetch", "web.page.read", frozenset({1}), None, "web_read"),
    # #553: one of MC's own cards (its pinned persona's skills), by name; read-only, no egress.
    "open_card_v1": Handler("minimoi_open_card", "mc.skill.read", frozenset({1}), None, "none"),
    # #594: keyword search of MC's own Vault index (the owner's access rules apply at index time); read-only, internal only.
    "vault_search_v1": Handler("minimoi_vault_search", "vault.mc.search", frozenset({1}), None, "none"),
    # T12: sealed Harbor Planning snapshots, host-injected; read-only, no live git or Dropbox.
    "shared_lookup_v1": Handler("minimoi_shared_lookup", "planning.harbor.lookup", frozenset({1}), None, "none"),
    "guest_reject_v1": Handler("minimoi_guest_request_reject", "guest.reject_request", frozenset({3}),
                               "guest_readback_v1", "none"),
    "issue_comment_v1": Handler("minimoi_issue_comment", "issue.comment", frozenset({3}), "github_receipt_v1",
                                "github_write"),
    "data_repair_ticket_v1": Handler("minimoi_data_repair_ticket", "issue.create_data_repair", frozenset({3}),
                                     "github_receipt_v1", "github_write"),
    # Robert's own issue work, done by an agent on his yes: a new issue, or a change to one (title, body, labels, state).
    "issue_create_v1": Handler("minimoi_issue_create", "issue.create", frozenset({3}), "github_receipt_v1",
                               "github_write"),
    "issue_update_v1": Handler("minimoi_issue_update", "issue.update", frozenset({3}), "github_receipt_v1",
                               "github_write"),
    "lesson_adopt_v1": Handler("minimoi_lesson_propose", "lessons.adopt", frozenset({3}), "lesson_readback_v1", "none"),
    # Ordinary private actions with read-back and undo: tier 2 (kept at once from Robert's own words, spec §10.2).
    "preference_keep_v1": Handler("minimoi_keep_preference", "lessons.keep_preference", frozenset({2}),
                                  "lesson_readback_v1", "none", "lesson_revoke_v1"),
    "preference_revoke_v1": Handler("minimoi_revoke_preference", "lessons.revoke_preference", frozenset({2}),
                                    "lesson_readback_v1", "none"),
    "research_v1": Handler("minimoi_delegate_research", "delegate.start_research", frozenset({3}),
                           "job_started_v1", "delegation"),
    # Robert's yes (naming the proposal's code) to MC's build proposal: a build job whose brief is the design he was shown at
    # one exact revision, with his own note (#693) — tier 3 only.
    "build_v1": Handler("minimoi_delegate_build", "delegate.start_build", frozenset({3}), "job_started_v1", "delegation"),
    # #693: the state and result of a delegated job of this conversation, read-only. Named "delegation." so the
    # "delegate." floor (starting paid work, tier 3 only) stays what it is; a read starts nothing.
    "delegate_result_v1": Handler("minimoi_delegate_result", "delegation.result.read", frozenset({1}), None, "none"),
    # #789: one Telegram to Robert's own chat, on his request in this note (Chief of Staff's twin, cos_send_telegram).
    # His words are the approval (tier 2); the text is MC's, plain and capped; read back from Telegram's own receipt.
    "owner_telegram_v1": Handler("minimoi_owner_telegram", "owner.telegram.send", frozenset({2}), "telegram_receipt_v1",
                                 "telegram_owner"),
    # INIT-2026-0029 block 3: the readings (core/mc_tools/readings.py). GET only, nothing filed, changed or deployed.
    "change_impact_v1": Handler("minimoi_change_impact", "delivery.change_impact.read", frozenset({1}), None, "github_read"),
    "live_status_v1": Handler("minimoi_live_status", "delivery.live_status.read", frozenset({1}), None, "github_read"),
    # Asks the host to run its read-only morning gather again (core.morning.record.ask_again): a request file, no input.
    "morning_refresh_v1": Handler("minimoi_morning_refresh", "delivery.morning_record.refresh", frozenset({1}), None,
                                  "none"),
    "work_status_v1": Handler("minimoi_work_status", "work.status.read", frozenset({1}), None, "github_read"),
    # #913: the Build Log as its page shows it (core/mc_tools/build_log_read.py): a view or one item, from the queue file.
    "build_log_view_v1": Handler("minimoi_build_log_view", "guild.build_log.view", frozenset({1}), None, "none"),
    "build_log_item_v1": Handler("minimoi_build_log_item", "guild.build_log.item", frozenset({1}), None, "none"),
    # specs/mm13-path2.md section 1: the work threads MC is on (core/mc_tools/work_threads_read.py), read as mc.
    "work_threads_read_v1": Handler("minimoi_work_threads", "work.threads.read", frozenset({1}), None, "none"),
    # section 17: the notes the agents leave for him (core/mc_tools/agent_notes_read.py), from the register's files.
    "agent_notes_read_v1": Handler("minimoi_agent_notes", "notes.agents.read", frozenset({1}), None, "none"),
    # specs/action-log.md: the owner's list of actions and notes, kept by the partnership task service
    # (core/mc_tools/actions.py). MC's own seat calls it; nothing leaves MiniMoi.
    "actions_read_v1": Handler("minimoi_actions_read", "action_log.read", frozenset({1}), None, "none"),
    "actions_write_v1": Handler("minimoi_actions_write", "action_log.write", frozenset({2}), "action_log_readback_v1",
                                "none"),
    "access_invite_v1": Handler("minimoi_access_invite", "access.invite_user", frozenset({3}), "account_readback_v1",
                                "email"),
}
# Generated operation facts select explicit code-owned handlers; no policy is enabled here.
from domains.guild.board_operations import operations as _board_operations
for _op in _board_operations():
    if _op.tool:
        HANDLERS[_op.handler] = Handler(_op.tool, _op.capability,
            frozenset({1 if _op.effect == "read" else 2}),
            None if _op.effect == "read" else "board_readback_v1", "none",
            "board_conditional_undo_v1" if _op.undo else None)
HANDLERS["action_clarify_v1"] = Handler("minimoi_clarify_action", "guild.board.clarify", frozenset({1}), None, "none")
# Partnership v1.1 (B4 execution design v0.4-v0.6): MC leads tasks Robert confirmed. Records only: a delegated child's
# paid work starts at its card's admission, which is Robert's own exact approval in the portal (delegate.card, tier 3,
# re-checked by the authority), never one of these. Read-back is from the task service.
HANDLERS.update({
    "task_list_v1": Handler("minimoi_task_list", "partnership.task.read", frozenset({1}), None, "none"),
    "task_delegate_v1": Handler("minimoi_task_delegate", "partnership.task.delegate_child", frozenset({2}),
                                "task_readback_v1", "none"),
    "task_submit_v1": Handler("minimoi_task_submit", "partnership.task.submit_parent", frozenset({2}),
                              "task_readback_v1", "none"),
    # "Build it" on one Build Log item (MC front door spec A9): a proposal only; Robert confirms it in his task view.
    # Helper seats spec v0.4: a chartered task from his own note, the lead's read of it, and the lead's verdict. No owner click per task.
    "helper_ask_v1": Handler("minimoi_helper_ask", "partnership.helper.ask", frozenset({2}), "task_readback_v1", "none"),
    "helper_result_v1": Handler("minimoi_helper_result", "partnership.task.read", frozenset({1}), None, "none"),
    "helper_review_v1": Handler("minimoi_helper_review", "partnership.helper.review", frozenset({2}), "task_readback_v1", "none"),
    "task_build_item_v1": Handler("minimoi_build_item", "partnership.task.propose_build", frozenset({2}), "task_readback_v1", "none"),
    "task_accept_v1": Handler("minimoi_task_accept", "partnership.task.accept", frozenset({2}), "task_readback_v1",
                              "none"),
    "task_adopt_v1": Handler("minimoi_task_adopt", "partnership.task.adopt_interpretation", frozenset({2}),
                             "task_readback_v1", "none"),
})

# Belt and braces: whatever HANDLERS says, these capability families never go below tier 3.
FLOOR_3 = ("guest.reject", "guest.approve", "access.", "issue.", "delegate.", "deploy.", "repair.", "policy.")
# delegate.card (host runtime spec v0.5 R4.3-c, N1) is the one capability whose single exact approval covers several
# operations, a card's enumerated steps. Its floor is named on its own, so no narrowing of the families above lowers it.
FLOOR_3_CARD = CARD_CAPABILITY


class PolicyInvalid(ActionContractError):
    """The policy cannot be used. A fixed code, never file contents."""


def _no_duplicates(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise PolicyInvalid("policy_duplicate_key")
        out[key] = value
    return out


def _load_json(raw: bytes):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except PolicyInvalid:
        raise
    except (ValueError, UnicodeError, RecursionError):
        raise PolicyInvalid("policy_not_json") from None


def digest_of(doc: dict) -> str:
    """The canonical digest: sorted keys, no whitespace, UTF-8. Formatting never changes it; content always does."""
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Rule:
    capability: str
    tier: int
    handler: str
    tool: str
    verify: str | None
    undo: str | None
    egress: str
    max_operations_per_turn: int


@dataclass(frozen=True)
class CompiledPolicy:
    revision: str
    digest: str
    rules: dict                                     # tool name -> Rule
    authority_ref: str

    @property
    def version(self) -> str:
        return f"mc-policy:{self.revision}:{self.digest}"

    def rule_for(self, tool: str) -> Rule | None:
        return self.rules.get(tool)

    @property
    def tools(self) -> tuple:
        """The tools this policy enables, in catalogue order: what the plugin's operator list should name."""
        return tuple(name for name in catalogue.TOOLS if name in self.rules)


def _rule(row) -> Rule:
    if type(row) is not dict or set(row) != _RULE_FIELDS:
        raise PolicyInvalid("policy_rule_fields")
    handler = HANDLERS.get(row["handler"]) if type(row["handler"]) is str else None
    if handler is None:
        raise PolicyInvalid("policy_unknown_handler")
    tier = row["tier"]
    if (row["capability"] != handler.capability or row["version"] != 1 or type(row["version"]) is not int
            or row["actors"] != ["mc"] or row["origins"] != ["owner_turn"]
            or row["source_requirement"] != "current_owner_turn"):
        raise PolicyInvalid("policy_rule_mismatch")
    if type(tier) is not int or tier not in handler.tiers or row["approval"] != _APPROVAL_FOR_TIER.get(tier) \
            or (tier < 3 and (handler.capability.startswith(FLOOR_3) or handler.capability == FLOOR_3_CARD)):
        raise PolicyInvalid("policy_below_floor")
    if row["verify"] != handler.verify or (tier >= 2 and not handler.verify):
        raise PolicyInvalid("policy_verifier_mismatch")
    if row["undo"] != handler.undo or row["egress"] != handler.egress:
        raise PolicyInvalid("policy_rule_mismatch")
    limit = row["max_operations_per_turn"]
    if type(limit) is not int or not 1 <= limit <= 20:
        raise PolicyInvalid("policy_quota_invalid")
    return Rule(handler.capability, tier, row["handler"], handler.tool, handler.verify, handler.undo, handler.egress,
                limit)


def compile_policy(policy_raw: bytes, authority_raw: bytes) -> CompiledPolicy:
    """The usable policy, or PolicyInvalid. Both files are bytes as read; nothing else is consulted."""
    doc = _load_json(policy_raw)
    if type(doc) is not dict or set(doc) != {"schema", "revision", "rules"} or doc["schema"] != SCHEMA:
        raise PolicyInvalid("policy_schema")
    if type(doc["revision"]) is not str or not _REVISION.fullmatch(doc["revision"]):
        raise PolicyInvalid("policy_revision_invalid")
    # 96 (was 64 until #789 filled the example policy, which names every code-owned handler, to the cap).
    if type(doc["rules"]) is not list or not 1 <= len(doc["rules"]) <= 96:
        raise PolicyInvalid("policy_rules_invalid")
    rules = {}
    for row in doc["rules"]:
        rule = _rule(row)
        if rule.tool in rules:
            raise PolicyInvalid("policy_duplicate_rule")
        rules[rule.tool] = rule
    digest = digest_of(doc)
    auth = _load_json(authority_raw)
    if (type(auth) is not dict
            or set(auth) != {"schema", "revision", "digest", "approved_by", "approved_at", "ref"}
            or auth["schema"] != AUTHORITY_SCHEMA or not all(type(auth[k]) is str for k in auth)
            or not auth["approved_by"].strip() or not auth["approved_at"].strip() or not auth["ref"].strip()):
        raise PolicyInvalid("policy_authority_invalid")
    if auth["revision"] != doc["revision"] or not _DIGEST.fullmatch(auth["digest"]) or auth["digest"] != digest:
        raise PolicyInvalid("policy_unapproved")          # this exact file was not approved
    return CompiledPolicy(doc["revision"], digest, rules, auth["ref"][:200])


class PolicySource:
    """The installed policy, re-read when either file changes and swapped whole after validation. ``current()`` is
    (CompiledPolicy, None) or (None, diagnostic code): an invalid file never leaves the previous policy in force."""

    def __init__(self, policy_path, authority_path):
        self.policy_path, self.authority_path = policy_path, authority_path
        self._lock, self._stamp, self._state = threading.Lock(), None, (None, "policy_not_loaded")

    def _read(self, path):
        if not isinstance(path, str) or not os.path.isabs(path):
            raise PolicyInvalid("policy_path_invalid")
        try:
            with open(path, "rb") as f:
                st = os.fstat(f.fileno())
                if st.st_size > 256 * 1024:
                    raise PolicyInvalid("policy_too_large")
                return f.read(), (st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError:
            raise PolicyInvalid("policy_unreadable") from None

    def current(self):
        with self._lock:
            try:
                policy_raw, a = self._read(self.policy_path)
                authority_raw, b = self._read(self.authority_path)
            except PolicyInvalid as exc:
                self._stamp, self._state = None, (None, str(exc))
                return self._state
            if (a, b) != self._stamp:
                try:
                    self._state = (compile_policy(policy_raw, authority_raw), None)
                except PolicyInvalid as exc:
                    self._state = (None, str(exc))
                self._stamp = (a, b)
            return self._state


def _main(argv):
    if len(argv) == 2 and argv[0] == "digest":
        with open(argv[1], "rb") as f:
            doc = _load_json(f.read())
        print(digest_of(doc))
        return 0
    if len(argv) == 3 and argv[0] == "check":
        policy, problem = PolicySource(os.path.abspath(argv[1]), os.path.abspath(argv[2])).current()
        if policy is None:
            print(f"INVALID: {problem}")
            return 1
        print(json.dumps({"version": policy.version, "tools": list(policy.tools),
                          "tiers": {t: r.tier for t, r in policy.rules.items()}}, indent=1))
        return 0
    print(__doc__.split("Operator use:")[1])
    return 2


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
