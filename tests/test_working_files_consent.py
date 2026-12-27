"""The owner's read-only consent travels workstation -> Parameter Store -> host without being printed (issue 977).
A fake ``aws`` stands in for the real tool; nothing here reaches a network."""
import json
import os
import stat
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUT = ROOT / "scripts/operations/working_files_consent_put.sh"
WORKER = ROOT / "scripts/operations/working_files_worker.sh"
RECORD = {"access_token": "at-SECRET", "refresh_token": "rt-SECRET", "account_id": "dbid:fixture", "app": "MiniMoi Working Files",
          "expires_at": 1}


def fake_aws(tmp_path, body="cat \"$STORE\""):
    exe = tmp_path / "aws"
    exe.write_text("#!/bin/bash\necho \"$@\" >> \"$CALLS\"\ncase \"$2\" in\n  put-parameter) for a in \"$@\"; do case \"$a\" in file://*) "
                   "cp \"${a#file://}\" \"$STORE\";; esac; done ;;\n  get-parameter) " + body + " ;;\nesac\n")
    exe.chmod(0o755)
    return exe


def run(cmd, tmp_path, **env):
    full = dict(os.environ, AWS=str(tmp_path / "aws"), AWSCLI=str(tmp_path / "aws"), CALLS=str(tmp_path / "calls"),
                STORE=str(tmp_path / "param"), **env)
    return subprocess.run(["bash", *map(str, cmd)], capture_output=True, text=True, env=full)


def consent_file(tmp_path, record=RECORD, mode=0o600):
    f = tmp_path / "consent.json"
    f.write_text(json.dumps(record))
    f.chmod(mode)
    return f


def host(tmp_path, account="dbid:fixture"):
    sec = tmp_path / "base/working-files/secrets"
    sec.mkdir(parents=True)
    (sec / "registry.json").write_text(json.dumps({"account": account, "app": "MiniMoi Working Files"}))
    (sec / "oauth.json").write_text("OLD")
    return sec


def test_the_consent_goes_up_and_comes_down_without_being_printed(tmp_path):
    fake_aws(tmp_path)
    up = run([PUT, "dev", consent_file(tmp_path)], tmp_path)
    assert up.returncode == 0 and "/minimoi/staging/working_files_consent" in up.stdout
    calls = (tmp_path / "calls").read_text()
    assert "SecureString" in calls and "file://" in calls
    sec = host(tmp_path)
    down = run([WORKER, "consent", "dev"], tmp_path, MINIMOI_WF_BASE=str(tmp_path / "base"))
    assert down.returncode == 0, down.stdout + down.stderr
    assert json.loads((sec / "oauth.json").read_text()) == RECORD
    assert stat.S_IMODE((sec / "oauth.json").stat().st_mode) == 0o600
    for text in (up.stdout, up.stderr, down.stdout, down.stderr, calls):
        assert "SECRET" not in text


def test_the_put_refuses_what_is_not_an_owner_only_consent_record(tmp_path):
    fake_aws(tmp_path)
    for record, mode in (({"refresh_token": "x"}, 0o600), (RECORD, 0o644), (dict(RECORD, pad="x" * 5000), 0o600)):
        out = run([PUT, "dev", consent_file(tmp_path, record, mode)], tmp_path)
        assert out.returncode == 2 and not (tmp_path / "calls").exists()
    assert run([PUT, "prod", consent_file(tmp_path)], tmp_path).returncode == 2
    assert run([PUT, "dev", tmp_path / "missing.json"], tmp_path).returncode == 2


def test_the_host_keeps_the_old_consent_when_the_new_one_is_wrong(tmp_path):
    sec = host(tmp_path, account="dbid:another")                  # a consent for another store account
    fake_aws(tmp_path)
    (tmp_path / "param").write_text(json.dumps(RECORD))
    out = run([WORKER, "consent", "dev"], tmp_path, MINIMOI_WF_BASE=str(tmp_path / "base"))
    assert out.returncode == 1 and (sec / "oauth.json").read_text() == "OLD" and not (sec / ".oauth.json.new").exists()
    fake_aws(tmp_path, body="exit 254")                           # the value cannot be read
    out = run([WORKER, "consent", "dev"], tmp_path, MINIMOI_WF_BASE=str(tmp_path / "base"))
    assert out.returncode == 1 and (sec / "oauth.json").read_text() == "OLD" and "SECRET" not in out.stdout + out.stderr
