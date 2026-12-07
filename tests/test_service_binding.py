"""
tests/test_service_binding.py — issue #82.

The portal reaches every backend in minimoi_portal/config.py over the container
network. A backend that binds only to localhost or 127.0.0.1 inside its container
cannot be reached, which is how Chief of Staff failed in July. This static test
reads each backend's serving command and fails when its bind host is anything but
0.0.0.0, or when a backend is added to config.py without a mapping here.
"""
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG = REPO_ROOT / "minimoi_portal" / "config.py"
ALL_INTERFACES = "0.0.0.0"


# ── Reading a bind host out of a serving command ──────────────────────────────
# One pattern per way a backend is served here: Flask app.run(host=...),
# gunicorn --bind HOST:PORT, uvicorn --host HOST.
_BIND_PATTERNS = {
    "flask": re.compile(r"app\.run\(\s*host\s*=\s*['\"]([^'\"]+)['\"]"),
    "gunicorn": re.compile(r"--bind\s+([^:\s\"']+):"),
    "uvicorn": re.compile(r"--host\s+['\"]?([^\s'\"]+)"),
}


def bind_hosts(text, kind):
    """Every bind host the given kind of serving command names in text."""
    return _BIND_PATTERNS[kind].findall(text)


# ── Where each portal backend is served ───────────────────────────────────────
# backend name in config.py → (Dockerfile that starts it, file holding the bind, kind).
# The Dockerfile must name the serving file, so a moved entry point is noticed.
SERVED_BY = {
    "CURATOR_BACKEND": ("docker/Dockerfile.curator", "domains/curator/curator_server.py", "flask"),
    "GERMAN_BACKEND": ("docker/Dockerfile.german", "domains/german/html_server.py", "flask"),
    "PORTUGUESE_BACKEND": ("docker/Dockerfile.portuguese", "domains/portuguese/html_server.py", "flask"),
    "COS_BACKEND": ("docker/Dockerfile.cos-scheduler", "docker/Dockerfile.cos-scheduler", "gunicorn"),
    "IOTCONNECT_BACKEND": ("prototype-lab/projects/project-iot-connect/Dockerfile",
                           "prototype-lab/projects/project-iot-connect/scripts/start-app.sh", "uvicorn"),
}


def portal_backends():
    """Names of the backend URLs the portal proxies to, as assigned in config.py."""
    return re.findall(r"^([A-Z_]+_BACKEND)\s*=", CONFIG.read_text(), flags=re.M)


def test_every_portal_backend_has_a_binding_check():
    unmapped = sorted(set(portal_backends()) - set(SERVED_BY))
    assert not unmapped, (
        f"{unmapped} added to minimoi_portal/config.py without a binding check: "
        "add where it is served to SERVED_BY in tests/test_service_binding.py (issue #82)."
    )


@pytest.mark.parametrize("backend", sorted(SERVED_BY))
def test_backend_binds_all_interfaces(backend):
    dockerfile, serving_file, kind = SERVED_BY[backend]
    docker_text = (REPO_ROOT / dockerfile).read_text()
    entry = Path(serving_file).name
    assert entry in docker_text or serving_file == dockerfile, (
        f"{dockerfile} no longer starts {serving_file}; update SERVED_BY for {backend}."
    )
    hosts = bind_hosts((REPO_ROOT / serving_file).read_text(), kind)
    assert hosts, f"No {kind} bind host found in {serving_file} for {backend}."
    wrong = [h for h in hosts if h != ALL_INTERFACES]
    assert not wrong, (
        f"{backend} binds to {wrong} in {serving_file}; the portal can only reach it on "
        f"{ALL_INTERFACES} (issue #82)."
    )


def test_cos_web_and_scheduler_images_agree():
    # Both Chief of Staff images serve the same app; neither may drift to localhost.
    for dockerfile in ("docker/Dockerfile.cos", "docker/Dockerfile.cos-scheduler"):
        hosts = bind_hosts((REPO_ROOT / dockerfile).read_text(), "gunicorn")
        assert hosts == [ALL_INTERFACES], f"{dockerfile} binds to {hosts}"


# ── The reader itself catches a localhost bind ────────────────────────────────
@pytest.mark.parametrize("kind,text,expected", [
    ("flask", "app.run(host='127.0.0.1', port=PORT)", ["127.0.0.1"]),
    ("flask", 'app.run(host="localhost", port=port, debug=False)', ["localhost"]),
    ("gunicorn", "exec gunicorn --workers 1 --bind 127.0.0.1:${PORT:-8769} app", ["127.0.0.1"]),
    ("uvicorn", 'exec uvicorn app.main:app --host localhost --port "8095"', ["localhost"]),
])
def test_reader_finds_a_localhost_bind(kind, text, expected):
    assert bind_hosts(text, kind) == expected
