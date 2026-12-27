"""The scheduler's image copies single folders, and the partnership worker runs the dispatcher's store from it. The store loads
some modules only when it finishes a claim or parks a question, so a folder missing from the image shows up in live work, not at
the start. This lays out what the Dockerfile copies and resolves every import."""
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/staging"))
import beta_dev_deploy as op  # noqa: E402

# Never run from this image: the Mac's relay and runner, the portal's handlers, the Telegram bot, the Guild migrations,
# and what the two tutors load from their own images (the partners use only tutor_sessions' request type).
ELSEWHERE = {
    "core/domain_operations/tutor_sessions.py", "core/domain_operations/tutor_settings.py",
    "core/mc_delegation_dispatcher/relay.py", "core/mc_delegation_runner/runner.py", "core/mc_domain_actions/guest.py",
    "core/mc_tools/board_adapter.py", "core/mc_tools/job_starts.py", "core/minimoi_actions/standing_store.py",
    "core/telegram/telegram_bot.py", "domains/guild/db/migrate.py", "domains/guild/db/reconcile.py"}


@pytest.fixture(scope="module")
def image(tmp_path_factory):
    app = tmp_path_factory.mktemp("scheduler-image")
    for source, dest in re.findall(r"^COPY (\S+) (\S+)$", (ROOT / "docker/Dockerfile.cos-scheduler").read_text(), re.M):
        if source.startswith("docker/"):
            continue
        dest = dest.removeprefix("/app/")          # WORKDIR; as written, an absolute path would leave the temporary folder
        if (ROOT / source).is_dir():
            shutil.copytree(ROOT / source, app / dest, dirs_exist_ok=True, ignore=lambda folder, names: [
                n for n in names if n == "__pycache__" or not (n.endswith(".py") or (pathlib.Path(folder) / n).is_dir())])
        else:
            (app / dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / source, app / dest)
    return app


def test_every_import_resolves_in_the_scheduler_image(image):
    done = subprocess.run([sys.executable, "-c", op.IMPORT_CHECK, str(image), *map(str, sorted(image.rglob("*.py")))],
                          capture_output=True, text=True, check=True)
    missing = {line.split(": ")[0]: line for line in json.loads(done.stdout.strip().splitlines()[-1])}
    assert {path: line for path, line in missing.items() if path not in ELSEWHERE} == {}
    assert ELSEWHERE <= set(missing), "resolves now: take it off the list"


@pytest.mark.parametrize("module", [
    "services.partnership_tasks.worker", "services.partnership_tasks.http_api", "services.partnership_tasks.harness_port",
    "core.mc_delegation_dispatcher.store", "core.mc_delegation_dispatcher.paid_completion",
    "core.mc_delegation_dispatcher.paid_invocation", "services.agent_executor_operator.question_parking"])
def test_what_the_worker_and_the_task_service_load_imports_there(image, module):
    done = subprocess.run([sys.executable, "-B", "-I", "-c", f"import sys; sys.path.insert(0, {str(image)!r}); import {module} as m; "
                           f"assert m.__file__.startswith({str(image)!r}), m.__file__"], cwd=image, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_health_helper_can_report_even_when_all_hosts_are_silent(image):
    check = f"""
import sys
sys.path.insert(0, {str(image)!r})
from types import SimpleNamespace
from services.helper_seats.types import health_check
note = health_check(SimpleNamespace(health_dir="absent", now=None, ask_model=None), {{}})
assert note["hosts_reporting"] == []
assert set(note["hosts_silent"]) >= {{"dev", "ec2", "mac"}}, note
assert note["note_by"] == "deterministic" and "No report from:" in note["note"]
"""
    subprocess.run([sys.executable, "-B", "-I", "-c", check], cwd=image, check=True)
