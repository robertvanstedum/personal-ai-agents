"""The production VAPID key script (#787): the owner runs it once, on the Mac, with the production AWS profile.
A fake aws records what it is given; openssl is real. No AWS call is made."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "operations" / "push_prod_key.sh"
OPS = REPO / "scripts" / "operations" / "deploy_mc_container_ec2.sh"

FAKE_AWS = r"""#!/bin/bash
# get-parameter: exit and stderr from $FAKE_GET; put-parameter: copy the value file's bytes and record the args.
echo "$*" >> "$FAKE_DIR/calls"
if [[ "$2" == get-parameter ]]; then
  case "$FAKE_GET" in
    found) echo 1; exit 0 ;;
    missing) echo "An error occurred (ParameterNotFound) when calling the GetParameter operation:" >&2; exit 254 ;;
    *) echo "Unable to locate credentials" >&2; exit 253 ;;
  esac
fi
if [[ "$2" == put-parameter ]]; then
  for a in "$@"; do [[ "$a" == file://* ]] && cp "${a#file://}" "$FAKE_DIR/stored.pem"; done
  [[ " $* " == *" --overwrite "* ]] && echo overwrite > "$FAKE_DIR/overwrite"
  echo 1; exit 0
fi
exit 9
"""

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


def run(tmp_path, get):
    aws = tmp_path / "aws"
    aws.write_text(FAKE_AWS)
    aws.chmod(0o755)
    env = dict(os.environ, MINIMOI_AWS_CLI=str(aws), FAKE_DIR=str(tmp_path), FAKE_GET=get, TMPDIR=str(tmp_path))
    return subprocess.run(["bash", str(SCRIPT)], capture_output=True, text=True, env=env)


def test_it_stores_one_p256_key_and_prints_only_the_public_key(tmp_path):
    done = run(tmp_path, "missing")
    assert done.returncode == 0, done.stderr
    stored = (tmp_path / "stored.pem").read_text()
    assert "BEGIN EC PRIVATE KEY" in stored
    body = "".join(stored.splitlines()[1:-1])
    assert body not in done.stdout + done.stderr                          # the private key is never printed
    (public,) = re.findall(r"public key \(87 chars\): ([A-Za-z0-9_-]{87})", done.stdout)
    derived = subprocess.run(["openssl", "ec", "-in", str(tmp_path / "stored.pem"), "-pubout", "-outform", "DER"],
                             capture_output=True).stdout[-65:]
    import base64
    assert base64.urlsafe_b64encode(derived).decode().rstrip("=") == public
    calls = (tmp_path / "calls").read_text()
    assert "--type SecureString" in calls and "/minimoi/production/push_vapid_private_key" in calls
    assert not (tmp_path / "overwrite").exists()
    assert not [p for p in tmp_path.iterdir() if p.is_dir()]               # the temp folder and its key are erased


def test_an_existing_key_is_never_replaced(tmp_path):
    done = run(tmp_path, "found")
    assert done.returncode == 2 and "already exists" in done.stderr
    assert "put-parameter" not in (tmp_path / "calls").read_text()


def test_an_unreadable_parameter_store_changes_nothing(tmp_path):
    done = run(tmp_path, "denied")
    assert done.returncode == 2 and "cannot tell" in done.stderr
    assert "put-parameter" not in (tmp_path / "calls").read_text()


def test_it_names_the_parameter_push_on_reads():
    assert "PARAM=/minimoi/production/push_vapid_private_key" in SCRIPT.read_text()
    assert "PUSH_KEY_PARAM=/minimoi/production/push_vapid_private_key" in OPS.read_text()
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
