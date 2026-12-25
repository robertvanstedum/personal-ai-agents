"""The repository is public: private Guild files stay out of it, and are still found when present."""
import json
import subprocess
from pathlib import Path

from domains.guild import private_paths as pp

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ("data/guild/private", "data/guild/career_opportunities.json", "domains/guild/data/network_companies.json",
           "domains/german/data/sessions", "domains/german/data/transcripts", "domains/german/data/writing_sessions",
           "domains/german/data/config/writing_sessions.json", "static/public/preview",
           "minimoi_portal/static/preview/manifest.json")


def test_private_paths_are_not_tracked():
    out = subprocess.run(["git", "ls-files", "--", *PRIVATE], cwd=ROOT, check=True, capture_output=True, text=True)
    assert out.stdout == ""


def test_tracked_context_holds_no_career_data():
    career = json.loads(pp.CONTEXT_TEMPLATE.read_text())["career_focus"]
    assert career["active"] is False
    assert not any(career[k] for k in ("deadline", "milestones", "target_roles", "geo_priority", "narrative"))


def test_context_prefers_the_file_beside_the_live_queue(tmp_path, monkeypatch):
    monkeypatch.delenv("GUILD_COS_CONTEXT_PATH", raising=False)
    monkeypatch.setattr(pp, "PRIVATE_DIR", tmp_path / "private")
    monkeypatch.setenv("GUILD_QUEUE_PATH", str(tmp_path / "guild" / "build_queue.json"))
    assert pp.cos_context_path() == pp.CONTEXT_TEMPLATE
    # An edit with no live file yet lands beside the queue, never in the tracked template.
    assert pp.cos_context_write_path() == tmp_path / "guild" / "cos_context.json"
    (tmp_path / "guild").mkdir()
    (tmp_path / "guild" / "cos_context.json").write_text("{}")
    assert pp.cos_context_path() == tmp_path / "guild" / "cos_context.json"


def test_context_edit_without_a_queue_goes_to_the_private_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("GUILD_COS_CONTEXT_PATH", raising=False)
    monkeypatch.delenv("GUILD_QUEUE_PATH", raising=False)
    monkeypatch.setattr(pp, "PRIVATE_DIR", tmp_path)
    assert pp.cos_context_write_path() == tmp_path / "cos_context.json"


def test_new_files_in_the_private_looking_folders_are_ignored():
    """Owner rule, 24 December 2026: a planning or handoff document written in a worktree must not be picked up by a
    plain ``git add``. The public scaffold's tracked files stay tracked."""
    import subprocess
    root = Path(__file__).resolve().parents[1]
    for path in ("planning-studio/initiatives/INIT-x/handoffs/NEW.md", "data/guild/agent_requests/requests/r-1/request.json",
                 "data/handoffs/h.md"):
        assert subprocess.run(["git", "check-ignore", "-q", path], cwd=root).returncode == 0, path
    tracked = subprocess.run(["git", "ls-files", "planning-studio"], cwd=root, capture_output=True, text=True).stdout.split()
    assert tracked, "the public scaffold is still tracked"
