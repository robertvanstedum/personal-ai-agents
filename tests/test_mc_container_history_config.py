"""#553 step 1: MC's container config keeps history and the prompt lean, in the keys OpenClaw 2026.12.16 accepts
(gateway/config-agents/heartbeat-compaction-and-streaming.md, workspace-and-bootstrap.md, tools/skills.md).
OpenClaw 2026.12.16 rejects agents.defaults.compaction.mode; keepRecentTokens is the verbatim tail."""
import json
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CONFIG = json.loads((REPO / "docker/mc-agent-container/openclaw.json").read_text())
PIN = json.loads((REPO / "services/mc_operations/personas/mc-chat/pin.json").read_text())["release"]


def test_compaction_is_on_so_a_long_chat_never_locks_mc_out():
    """15 Nov production: with threshold compaction off (#553), one MC conversation reached 116k tokens of a 131k window
    and its replies stopped after 1-142 tokens (stopReason=length), locking Robert out of MC in that chat. Robert: "I need
    MC always available no matter what." Compaction is on again (OpenClaw 2026.12.16 keeps a 20k verbatim tail;
    MiniMoi keeps the whole transcript and MC can search the Vault, so a summarised older part is recoverable).
    No memory flush: MiniMoi owns MC's memory, not MEMORY.md."""
    d = CONFIG["agents"]["defaults"]
    assert d["compaction"] == {"enabled": True, "keepRecentTokens": 20000, "memoryFlush": {"enabled": False}}
    assert "mode" not in d["compaction"]
    assert CONFIG.get("skills", {}).get("workshop") is None
    for name in ("mc-agent", "mc-chat"):
        assert "heartbeat" not in CONFIG["agents"]["entries"][name]
    # Pruning only soft-trims OLD tool results (over 4,000 chars: first and last 1,500 kept) after 30 min idle, in the
    # in-memory context sent to the model; conversation text, images and the transcript on disk are never touched, and
    # the hard-clear step that replaces whole results is off.
    assert d["contextPruning"] == {"mode": "cache-ttl", "ttl": "30m", "hardClear": {"enabled": False}}
    assert d["skipBootstrap"] is True
    assert "contextInjection" not in d                                # never "never": the base persona stays


def test_the_gateway_models_set_no_compaction_budget():
    script = (f"const m=require({json.dumps(str(REPO / 'docker/mc-agent-container/model-access.cjs'))});"
              "console.log(JSON.stringify(m.overlay(process.env).models.providers['minimoi-gateway'].models));")
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "MC_RUNTIME_MODEL_ACCESS": "plan",
           "MC_PLAN_MODEL": "anthropic/claude-opus-5", "MC_MODEL_GATEWAY_KEY": "sk-" + "a" * 20,
           "MC_METERED_ROUTES": "minimoi-gateway/minimoi-xai-strong"}
    r = subprocess.run(["node", "-e", script], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    (model,) = json.loads(r.stdout)
    assert model["contextWindow"] == 131072 and model["maxTokens"] == 8192 and "contextTokens" not in model


def test_the_conversation_lane_keeps_its_safety_limits():
    chat = CONFIG["agents"]["entries"]["mc-chat"]["tools"]
    assert "group:runtime" in chat["deny"] and chat["fs"]["workspaceOnly"] is True
    assert CONFIG["agents"]["entries"]["mc-chat"]["memory"]["search"]["enabled"] is False
    for agent in CONFIG["agents"]["entries"].values():        # publishes a skill at once (specs/mm13-path2.md section 20)
        assert "skill_library" in agent["tools"]["deny"]


# skill_workshop is back since 25 December, on the owner's word that MC proposes skills: OpenClaw reviews only a conversation that
# has the tool. The minimoi-tools plugin lets it list, view and draft, nothing else (specs/mm13-path2.md section 20).
BUILT_INS_KEPT = ["read", "ls", "web_search", "view_image", "session_status", "skill_workshop"]
BUILT_INS_DROPPED = ["write", "edit", "apply_patch", "sessions", "sessions_list", "sessions_history",
                     "sessions_search", "sessions_yield", "agents_wait", "conversations_list", "conversations_send",
                     "conversations_turn", "progress_card", "create_goal", "get_goal", "update_goal", "intent", "ask_user",
                     "tts", "github_identity_status"]


def test_the_conversation_lane_runs_cos_s_minimal_pattern_with_every_minimoi_tool():
    """Robert, 12 Nov ("Yes, both"): OpenClaw's built-ins trimmed to five, every MiniMoi tool kept (no usage data yet),
    the open-card tool included. Measured on 9.6: 77 tools / 67,036 schema chars -> 57 / 40,451."""
    chat = CONFIG["agents"]["entries"]["mc-chat"]["tools"]
    minimoi = CONFIG["plugins"]["entries"]["minimoi-tools"]["config"]["tools"]
    assert chat["profile"] == "minimal"
    assert chat["alsoAllow"] == BUILT_INS_KEPT + minimoi
    assert "minimoi_open_card" in minimoi and "minimoi_vault_search" in minimoi and "minimoi_initiative_read" in minimoi
    assert "minimoi_delegate_result" in minimoi
    # 56: +web_fetch (#584), +vault_search (#594), +initiative_read (#680), +delegate_result (#693): read-only.
    # 60: +planning_read, +repository_read (read-only), +planning_write, +repository_save (6701b405, 5c8abcea). The two
    # writes are tier 2 in core/mc_tools/policy.py, each with a read-back verifier; a new write tool is a review point.
    assert {"minimoi_planning_read", "minimoi_planning_write", "minimoi_repository_read", "minimoi_repository_save"} <= set(minimoi)
    # 61: +owner_telegram (#789): a write, tier 2, verified from Telegram's own receipt; only to his own chat, on his request.
    assert "minimoi_owner_telegram" in minimoi
    # 64: +change_impact, +live_status, +work_status (INIT-2026-0029 block 3): read-only, tier 1.
    assert {"minimoi_change_impact", "minimoi_live_status", "minimoi_work_status"} <= set(minimoi)
    # 67: +morning_refresh: asks the host to run its read-only morning gather again.
    # 66: +build_log_view, +build_log_item (#913): read-only, tier 1.
    assert {"minimoi_build_log_view", "minimoi_build_log_item"} <= set(minimoi)
    assert "minimoi_shared_lookup" in minimoi
    # 69: +build_log_set_status (GitHub issue 950): a proposal; the change is tier 3, made only on the owner's yes with the code.
    assert "minimoi_build_log_set_status" in minimoi
    # 70: +work_threads (specs/mm13-path2.md section 1): read-only, tier 1.
    assert "minimoi_work_threads" in minimoi
    # 71: +thread_ask (specs/mm13-path2.md section 4): a write, tier 2: MC's own words on a work thread the owner opened.
    assert "minimoi_thread_ask" in minimoi
    # 72: +escalate (specs/mm13-path2.md section 9): a write, tier 2: the record and one fixed line to the owner's own phone.
    assert "minimoi_escalate" in minimoi
    # 73: +agent_notes (specs/mm13-path2.md section 17): read-only, tier 1.
    assert "minimoi_agent_notes" in minimoi
    # 75: +actions_read (read-only, tier 1), +actions_write (specs/action-log.md): a write, tier 2, to the owner's Action
    # Log through the task service, with a receipt; refused there unless his seat holds the permission.
    assert {"minimoi_actions_read", "minimoi_actions_write"} <= set(minimoi)
    # The two tutor entries require a separate opt-in and an admitted owner turn.
    assert {"minimoi_tutor_read", "minimoi_tutor_save"} <= set(minimoi)
    assert CONFIG["plugins"]["entries"]["minimoi-tools"]["config"].get("tutorEnabled", False) is False
    # 78: +curator_save (specs/partner-saves-to-curator.md): a write, tier 2, with its own switch, off here.
    assert "minimoi_curator_save" in minimoi
    assert CONFIG["plugins"]["entries"]["minimoi-tools"]["config"].get("curatorEnabled", False) is False
    assert len(minimoi) == 78
    assert not set(BUILT_INS_DROPPED) & set(chat["alsoAllow"])
    # The cards, the persona and the handbook name no dropped tool.
    texts = [p.read_text() for p in (REPO / "services/mc_operations/personas/mc-chat/releases" / PIN).rglob("*.md")]
    texts += [p.read_text() for p in (REPO / "services/mc_operations/handbook/v0.1.3").rglob("*.md")]
    for name in BUILT_INS_DROPPED:
        if name in ("write", "edit", "intent", "sessions"):        # ordinary English words; check them as tool names
            name = f"`{name}`"
        assert not any(name in t for t in texts), name
    # The plan/agent lane is unchanged by this trim.
    assert CONFIG["agents"]["entries"]["mc-agent"]["tools"]["profile"] == "full"
