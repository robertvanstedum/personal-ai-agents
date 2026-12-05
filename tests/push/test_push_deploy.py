"""Phone push deploy plumbing (#787): the operator command, the compose entries and the pinned library."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
OPS = REPO / "scripts" / "operations" / "deploy_mc_container_ec2.sh"
PROD = REPO / "docker-compose.prod.yml"


def _env(service) -> dict:
    return dict(item.partition("=")[::2] for item in service.get("environment") or [])


def test_push_command_keeps_secrets_in_root_only_files():
    text = OPS.read_text()
    assert subprocess.run(["bash", "-n", str(OPS)]).returncode == 0
    assert 'push) push "${2:-}";;' in text and "push on|off|status" in text
    body = text[text.index("push() {"):text.index('\ncase "${1:-}" in')]
    assert "PUSH_KEY_PARAM=/minimoi/production/push_vapid_private_key" in text
    assert "--with-decryption" in body and body.count('chmod 0600 "$tmp"') == 2
    for line in re.findall(r"set_env_keys [^\n]*(?:\\\n[^\n]*)?", body):
        assert "$tmp" not in line and "vapid-private.pem" not in line and "/token" not in line
        assert set(re.findall(r"MINIMOI_[A-Z_]+", line)) <= {"MINIMOI_PUSH", "MINIMOI_PUSH_VAPID_PUBLIC",
                                                             "MINIMOI_PUSH_RAISE_TOKENS", "MINIMOI_PUSH_RAISE_URL"}
    assert '"chief-of-staff:$digest"' in body                              # the token's hash, never the token


def test_compose_is_off_by_default_and_mounts_folders_only():
    services = yaml.safe_load(PROD.read_text())["services"]
    portal, cos = _env(services["portal"]), _env(services["cos-scheduler"])
    assert portal["MINIMOI_PUSH"] == "${MINIMOI_PUSH:-off}"
    assert portal["MINIMOI_PUSH_DIR"] == "/app/runtime/guild/push"          # inside the guild folder mount
    assert portal["MINIMOI_PUSH_VAPID_KEY_FILE"] == "/run/secrets/push/vapid-private.pem"
    assert cos["MINIMOI_PUSH_RAISE_URL"] == "${MINIMOI_PUSH_RAISE_URL:-}"
    assert "${MINIMOI_ROOT:-/opt/minimoi}/push:/run/secrets/push:ro" in services["portal"]["volumes"]
    assert "${MINIMOI_ROOT:-/opt/minimoi}/push-raise:/run/secrets/push-raise:ro" in services["cos-scheduler"]["volumes"]
    assert not [v for v in services["cos-agent-a"].get("volumes", []) if "push" in str(v)]
    assert not [v for s in services.values() for v in s.get("volumes", []) if "push_subscriptions" in str(v)]


def test_pywebpush_is_pinned_with_its_closure():
    pins = dict(line.split("==") for line in (REPO / "docker" / "requirements.portal.txt").read_text().splitlines()
                if "==" in line and not line.startswith("#"))
    assert pins["pywebpush"] == "2.3.0" and pins["py-vapid"] == "1.9.6" and pins["http-ece"] == "1.2.1"
    assert pins["cryptography"] == "46.0.4" and "aiohttp" in pins
