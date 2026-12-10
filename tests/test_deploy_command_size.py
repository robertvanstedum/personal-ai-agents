"""The first command the deploy job sends to the production host must fit AWS's 97 KB limit (it did not on 10 Dec 2026,
and the release stopped after its images were built). Builds that command from deploy.yml's own lines, then runs its
file writes against a scratch folder to show each file arrives byte for byte."""
from pathlib import Path
import re
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 97 * 1024
HEADROOM = 20 * 1024
# `base64 -w 0` is GNU; this stands in for it so the test also runs on a Mac.
BASE64 = 'base64(){ if [ "${1:-}" = "-w" ]; then shift 2; fi; if [ "${1:-}" = "-d" ]; then command base64 -d; else command base64 < "${1:-/dev/stdin}" | tr -d "\\n"; fi; }\n'


def step():
    jobs = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())["jobs"]
    run = next(s["run"] for s in jobs["deploy"]["steps"] if s.get("name") == "Push docker-compose.prod.yml to EC2")
    assignments = "".join(line + "\n" for line in run.splitlines() if re.match(r"\s*[A-Z_]+=\$\((base64|gzip|python3) ", line))
    parameters = re.search(r'--parameters "(commands=\[.*\])" \\\n', run).group(1)
    # The release manifest is built from a clean checkout only, which a test run need not be: a stand-in larger than
    # the real one (about 2 KB on 10 Dec 2026) takes its place.
    assignments, replaced = re.subn(r"RELEASE_MANIFEST=\$\(.*\)", "RELEASE_MANIFEST=$(printf 'x%.0s' {1..4096})", assignments)
    assert replaced == 1
    return assignments, parameters


def bash(script):
    return subprocess.run(["bash", "-c", "set -euo pipefail\n" + BASE64 + script], cwd=ROOT, check=True,
                          capture_output=True).stdout


def test_the_command_fits_with_room_to_grow():
    assignments, parameters = step()
    size = len(bash(assignments + 'printf "%s" "' + parameters + '"'))
    assert 10_000 < size < LIMIT - HEADROOM, size


def test_each_file_arrives_byte_for_byte(tmp_path):
    assignments, parameters = step()
    commands = re.findall(r'\\"(echo \$[A-Z_]+ \| base64 -d[^"\\]*)\\"', parameters)
    assert len(commands) >= 9
    for command in commands:
        variable = re.match(r"echo \$([A-Z_]+)", command).group(1)
        source = re.search(rf"^\s*{variable}=\$\((?:base64 -w 0|gzip -9 -c) ([^\s)]+)", assignments, re.M).group(1)
        target = re.search(r"> (/opt/minimoi/\S+)$", command)
        if target is None:      # the release manifest is piped into the installer, not written to a file
            continue
        arrived = tmp_path / variable
        bash(assignments + command.replace(target.group(1), str(arrived)))
        assert arrived.read_bytes() == (ROOT / source).read_bytes(), variable
