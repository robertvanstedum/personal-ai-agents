"""Plan watch and the daily note: what changed, what is due, what needs the owner. No model, no network."""
import json
from datetime import date

import pytest

from core.partner_notes import daily_note as D
from core.partner_notes import plan_watch as W

INIT = "initiatives/INIT-2026-0026-minimoi-1-3"
PLAN = """# Plan: MiniMoi 1.3

## Needs the owner this week

1. Read and edit this page.
2. A time for the intake conversation.
3. Principle 0 wording.
4. A fourth thing.

## Where things are
1. not a need
"""
ACTIONS = """# Actions
| No. | Action | Uses | Done when | By |
|---|---|---|---|---|
| CoS-1 | Keep the plan current. | `PLAN.md` | Right each Friday. | Standing |
| CoS-2 | Send a daily note. | `PLAN.md` | Five days. | From 7 Dec |
| CoS-3 | Get the documents reviewed. | x | Both in. | 9 Dec |
| ~~CoS-4~~ | Twin initiative. | x | Has a number. | 13 Dec |
| CoS-5 | Intake conversation. | x | Forms filled. | 13 Dec |
| CoS-6 | Finish the assessment. | x | Filled copy. | 20 Dec |
| MC-2 | Check skills. | x | Reply in. | Reply 8 Dec; first three 13 Dec |
| MC-3 | Follow the build. | x | Say it. | Standing |
| CoS-9 | DONE already. | x | x | 8 Dec |
"""


@pytest.fixture
def mirror(tmp_path):
    root = tmp_path / "tree"
    (root / INIT / "handoffs").mkdir(parents=True)
    (root / INIT / "PLAN.md").write_text(PLAN)
    (root / INIT / "handoffs" / "ACTIONS_FOR_COS_AND_MC.md").write_text(ACTIONS)
    (root / INIT / "handoffs" / "HANDOFF_X.md").write_text("# A handoff\nbody\n")
    (root / INIT / "documents").mkdir()
    (root / INIT / "documents" / "NOT_WATCHED.md").write_text("# nope\n")
    return root


def test_scan_watches_only_plan_and_handoffs(mirror):
    seen = W.scan(mirror)
    assert sorted(seen) == [f"{INIT}/PLAN.md", f"{INIT}/handoffs/ACTIONS_FOR_COS_AND_MC.md", f"{INIT}/handoffs/HANDOFF_X.md"]
    assert seen[f"{INIT}/PLAN.md"]["title"] == "Plan: MiniMoi 1.3"


def test_first_look_reports_a_count_not_a_list(mirror, tmp_path):
    obs = W.observe(mirror, tmp_path / "s", "cos")
    assert obs["first_look"] and obs["count"] == 3 and not obs["new"] and not obs["changed"]


def test_changes_show_until_acknowledged_and_each_partner_keeps_its_own_record(mirror, tmp_path):
    state = tmp_path / "s"
    W.acknowledge(state, "cos", W.observe(mirror, state, "cos"))
    assert W.observe(mirror, state, "cos")["first_look"] is False
    assert W.observe(mirror, state, "mc")["first_look"] is True      # mc has not looked yet
    (mirror / INIT / "PLAN.md").write_text(PLAN + "\nmore\n")
    (mirror / INIT / "handoffs" / "NEW.md").write_text("# New one\n")
    (mirror / INIT / "handoffs" / "HANDOFF_X.md").unlink()
    obs = W.observe(mirror, state, "cos")
    assert obs["changed"] == [f"{INIT}/PLAN.md"] and obs["new"] == [f"{INIT}/handoffs/NEW.md"]
    assert obs["removed"] == [f"{INIT}/handoffs/HANDOFF_X.md"]
    assert W.observe(mirror, state, "cos")["changed"] == obs["changed"]      # observing again changes nothing
    W.acknowledge(state, "cos", obs)
    again = W.observe(mirror, state, "cos")
    assert not (again["new"] or again["changed"] or again["removed"])


def test_symlinks_and_oversize_are_handled(mirror, tmp_path, monkeypatch):
    (mirror / INIT / "handoffs" / "LINK.md").symlink_to(tmp_path)
    monkeypatch.setattr(W, "FILE_MAX", 10)
    seen = W.scan(mirror)
    assert f"{INIT}/handoffs/LINK.md" not in seen
    assert seen[f"{INIT}/PLAN.md"]["sha256"] == "too-large"


def test_bad_partner_root_and_state_are_refused(mirror, tmp_path):
    with pytest.raises(W.WatchRefused) as e:
        W.observe(mirror, tmp_path, "grok")
    assert e.value.code == "watch_partner_unknown"
    with pytest.raises(W.WatchRefused) as e:
        W.scan(tmp_path / "missing")
    assert e.value.code == "watch_root_unreadable"
    (tmp_path / "plan-watch-cos.json").write_text("not json")
    with pytest.raises(W.WatchRefused) as e:
        W.observe(mirror, tmp_path, "cos")
    assert e.value.code == "watch_state_unreadable"


def test_needs_you_takes_only_the_owner_section():
    assert D.needs_you(PLAN) == ["Read and edit this page.", "A time for the intake conversation.", "Principle 0 wording.", "A fourth thing."]


def test_blank_actions_due_soon_past_and_closed():
    got = D.blank_actions(ACTIONS, "cos", date(2026, 12, 8))
    assert [g[0] for g in got] == ["CoS-3"]
    assert ("CoS-3", "Get the documents reviewed.", "due 9 Dec") in got
    assert all(g[0] not in ("CoS-1", "CoS-2", "CoS-4", "CoS-9") for g in got)      # standing, from, struck through, DONE
    late = D.blank_actions(ACTIONS, "cos", date(2026, 12, 12))
    assert ("CoS-3", "Get the documents reviewed.", "date passed (9 Dec)") in late
    assert [g[0] for g in D.blank_actions(ACTIONS, "mc", date(2026, 12, 7))] == ["MC-2"]
    assert D.blank_actions(ACTIONS, "mc", date(2026, 12, 5)) == []


def test_note_has_three_parts_and_no_more_than_three_needs(mirror, tmp_path):
    state = tmp_path / "s"
    first = D.run("cos", mirror, state, today=date(2026, 12, 8))
    assert "First look: watching 3 files" in first["text"]
    W.acknowledge(state, "cos", W.observe(mirror, state, "cos"))
    (mirror / INIT / "PLAN.md").write_text(PLAN.replace("Plan: MiniMoi 1.3", "Plan: MiniMoi 1.3 v1"))
    note = D.run("cos", mirror, state, today=date(2026, 12, 8))["text"]
    assert note.startswith("Chief of Staff, 8 Dec")
    assert "- updated: Plan: MiniMoi 1.3 v1 (INIT-2026-0026, PLAN.md)" in note
    assert "- CoS-3 due 9 Dec: Get the documents reviewed." in note
    needs = note.split("Needs you\n")[1]
    assert needs.count("\n") == 2 and "4." not in needs and "INIT-2026-0026: Read and edit this page." in needs
    assert note.index("Done") < note.index("Blank") < note.index("Needs you")


def test_send_acknowledges_only_after_a_confirmed_send(mirror, tmp_path):
    state = tmp_path / "s"
    calls = []

    def failing(text, ref=""):
        calls.append(ref)
        return {"state": "refused", "code": "not_set_up"}

    def working(text, ref=""):
        calls.append(ref)
        return {"state": "sent", "code": "written", "where": "file"}

    out = D.run("mc", mirror, state, today=date(2026, 12, 8), send=failing)
    assert not out["sent"] and not (state / "plan-watch-mc.json").exists()
    out = D.run("mc", mirror, state, today=date(2026, 12, 8), send=working)
    assert out["sent"] and json.loads((state / "plan-watch-mc.json").read_text())["partner"] == "mc"
    assert calls == ["daily-note-mc-2026-12-08"] * 2
    assert out["receipt"]["state"] == "sent"


def test_cli_prints_without_recording(mirror, tmp_path, capsys):
    import importlib.util, pathlib
    spec = importlib.util.spec_from_file_location("pdn", pathlib.Path(__file__).resolve().parents[2] / "scripts/partner_daily_note.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--partner", "cos", "--root", str(mirror), "--state", str(tmp_path / "s")]) == 0
    assert "Chief of Staff" in capsys.readouterr().out
    assert not (tmp_path / "s").exists()
    assert mod.main(["--partner", "cos", "--root", str(tmp_path / "nope"), "--state", str(tmp_path / "s")]) == 2


@pytest.fixture
def cos(monkeypatch, tmp_path):
    import sys
    from unittest.mock import MagicMock
    for name in ("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.background", "apscheduler.triggers",
                 "apscheduler.triggers.cron", "apscheduler.triggers.interval"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@127.0.0.1:1/none")
    monkeypatch.setenv("DISABLE_TELEGRAM_POLL", "1")
    monkeypatch.setenv("COS_BACKEND_TYPE", "grok")
    monkeypatch.setenv("MINIMOI_LIMITS_DIR", str(tmp_path / "limits"))
    monkeypatch.setenv("COS_REMINDERS_DIR", str(tmp_path / "reminders"))
    monkeypatch.delenv("MINIMOI_COS_MANAGED_REALTIME", raising=False)
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module
    yield module
    sys.modules.pop("domains.cos.chief_of_staff", None)


def test_cos_loop_j_is_wired_and_off_until_configured(cos, monkeypatch):
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    source = (root / "domains/cos/chief_of_staff.py").read_text()
    assert '"loop_j": {"name": "plan_daily_note"' in source
    assert 'lambda: _run_loop("loop_j", _run_plan_daily_note)' in source
    assert 'lambda: _run_loop("loop_k", lambda: _run_plan_daily_note("mc"))' in source
    jobs = json.loads((root / "config/scheduled_jobs.json").read_text())
    jobs = jobs["jobs"] if isinstance(jobs, dict) else jobs
    by_id = {j["id"]: j for j in jobs}
    for job_id, at, partner in (("cos-loop-j", "07:50", "cos"), ("cos-loop-k", "07:51", "mc")):
        assert by_id[job_id]["schedule"]["at"] == at and by_id[job_id]["schedule"]["tz"] == "America/Chicago"
        assert by_id[job_id]["evidence"]["path"].endswith(W._state_path("plan-watch", partner).as_posix())
    monkeypatch.delenv("MINIMOI_PLAN_WATCH_ROOT", raising=False)
    monkeypatch.delenv("MINIMOI_PLAN_WATCH_STATE", raising=False)
    assert cos._run_plan_daily_note() == {"off": True} == cos._run_plan_daily_note("mc")


def test_cos_loop_j_sends_to_a_test_file_off_production(cos, mirror, tmp_path, monkeypatch):
    out = tmp_path / "owner.jsonl"
    monkeypatch.setenv("MINIMOI_PLAN_WATCH_ROOT", str(mirror))
    monkeypatch.setenv("MINIMOI_PLAN_WATCH_STATE", str(tmp_path / "s"))
    monkeypatch.setenv("MINIMOI_OWNER_TELEGRAM_FILE", str(out))
    monkeypatch.setenv("MINIMOI_ROLE", "dev")
    monkeypatch.delenv("MINIMOI_OWNER_TELEGRAM_TO", raising=False)
    result = cos._run_plan_daily_note()
    assert result["sent"] and result["receipt"]["where"] == "file" and "text" not in result
    line = json.loads(out.read_text().splitlines()[0])
    assert line["partner"] == "cos" and "Built from the plan files" in line["text"]


def test_both_notes_run_on_the_owners_clock_not_the_containers(cos):
    """The container runs on UTC: without a zone, 07:50 went out at 01:50 in Chicago."""
    scheduler = cos.BackgroundScheduler.return_value
    jobs = {c.kwargs["id"]: c for c in scheduler.add_job.call_args_list}
    for loop, minute in (("loop_j", 50), ("loop_k", 51)):
        assert jobs[loop].args[1] == "cron"
        assert {k: str(jobs[loop].kwargs[k]) for k in ("hour", "minute", "timezone")} == {
            "hour": "7", "minute": str(minute), "timezone": "America/Chicago"}


def test_a_time_zone_that_cannot_be_loaded_never_stops_the_other_loops(cos, monkeypatch):
    import zoneinfo
    monkeypatch.setenv("COS_AGENT_TIMEZONE", "Nowhere/Town")
    assert str(cos._owner_zone()) == "America/Chicago"
    real = zoneinfo.ZoneInfo

    def missing(name):
        raise zoneinfo.ZoneInfoNotFoundError(name)

    monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
    scheduler = cos.BackgroundScheduler.return_value
    scheduler.reset_mock()
    cos._start_cos()
    started = {c.kwargs["id"] for c in scheduler.add_job.call_args_list}
    assert {"loop_f", "loop_r"} <= started and not {"loop_j", "loop_k"} & started
    scheduler.start.assert_called_once()
    assert "no time zone" in cos._loop_state["loop_k"]["error"]
    monkeypatch.setattr(zoneinfo, "ZoneInfo", real)


def _configured(monkeypatch, mirror, tmp_path, **env):
    monkeypatch.setenv("MINIMOI_PLAN_WATCH_ROOT", str(mirror))
    monkeypatch.setenv("MINIMOI_PLAN_WATCH_STATE", str(tmp_path / "s"))
    monkeypatch.delenv("MINIMOI_OWNER_TELEGRAM_TO", raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_mc_note_is_his_own_and_keeps_its_own_record(cos, mirror, tmp_path, monkeypatch):
    out = tmp_path / "owner.jsonl"
    _configured(monkeypatch, mirror, tmp_path, MINIMOI_ROLE="standby", MINIMOI_OWNER_TELEGRAM_FILE=str(out))
    cos._run_loop("loop_j", cos._run_plan_daily_note)
    cos._run_loop("loop_k", lambda: cos._run_plan_daily_note("mc"))
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert [(n["partner"], n["text"].split(",")[0]) for n in lines] == [("cos", "Chief of Staff"), ("mc", "Master Craftsman")]
    assert sorted(p.name for p in (tmp_path / "s").iterdir()) == ["plan-watch-cos.json", "plan-watch-mc.json"]
    assert cos._loop_state["loop_k"]["error"] is None and cos._loop_state["loop_k"]["last_result"]["sent"]


def test_on_production_each_note_uses_its_partners_bot_and_an_unsent_one_is_an_error(cos, mirror, tmp_path, monkeypatch):
    from core import owner_telegram
    _configured(monkeypatch, mirror, tmp_path, MINIMOI_ROLE="production", TELEGRAM_CHAT_ID="42")
    monkeypatch.setattr(owner_telegram, "_token_for", lambda partner: lambda: f"token-{partner}")
    posted, answers = [], []

    class Answer:
        def __init__(self, status, body):
            self.status_code, self.body = status, body

        def json(self):
            return self.body

    def post(url, json, **_):
        posted.append((url, json["chat_id"]))
        return answers.pop(0)

    monkeypatch.setattr("requests.post", post)
    answers += [Answer(200, {"ok": True, "result": {"message_id": 7}}), Answer(403, {"ok": False})]
    cos._run_loop("loop_j", cos._run_plan_daily_note)
    cos._run_loop("loop_k", lambda: cos._run_plan_daily_note("mc"))
    assert posted == [("https://api.telegram.org/bottoken-cos/sendMessage", 42), ("https://api.telegram.org/bottoken-mc/sendMessage", 42)]
    assert cos._loop_state["loop_j"]["last_result"]["receipt"]["where"] == "phone"
    assert cos._loop_state["loop_k"]["error"] == "daily note not sent: telegram_refused"
    assert [p.name for p in (tmp_path / "s").iterdir()] == ["plan-watch-cos.json"]      # his changes show again tomorrow


def test_production_compose_gives_only_the_scheduler_the_mirror_read_only_and_a_kept_record_folder():
    from pathlib import Path

    import yaml
    services = yaml.safe_load((Path(__file__).resolve().parents[2] / "docker-compose.prod.yml").read_text())["services"]
    named = [n for n, s in services.items() if "MINIMOI_PLAN_WATCH_ROOT" in str(s.get("environment"))]
    assert named == ["cos-scheduler"]                        # cos-bot shares the code; two senders would mean two notes
    scheduler = services["cos-scheduler"]
    env = dict(e.split("=", 1) for e in scheduler["environment"])
    mounts = [v for v in scheduler["volumes"] if isinstance(v, str)]
    assert "${MINIMOI_ROOT:-/opt/minimoi}/planning/tree:" + env["MINIMOI_PLAN_WATCH_ROOT"] + ":ro" in mounts
    assert "${MINIMOI_ROOT:-/opt/minimoi}/cos_reminders:" + env["MINIMOI_PLAN_WATCH_STATE"].rsplit("/", 1)[0] in mounts
    assert not any("planning/tree" in str(v) for v in services["portal"]["volumes"])
