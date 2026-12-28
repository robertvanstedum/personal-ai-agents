"""Run each process of tests/test_partner_tutor_end_to_end.py in its own real image.

A pytest plugin for the trial driver. The driver has no Docker access. It asks
run_trial.py on the host, through a shared folder, to start, freeze or stop one
of the trial's four services, and gets a yes or no back.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

CONTROL = Path("/trial/control")
SIGNALS = {"SIGSTOP": "pause", "SIGCONT": "unpause", "SIGTERM": "stop", "SIGKILL": "stop"}


def ask(action, name, **more):
    number = time.monotonic_ns()
    request, answer = CONTROL / f"{number}.ask", CONTROL / f"{number}.answer"
    draft = CONTROL / f"{number}.draft"
    draft.write_text(json.dumps(dict(action=action, name=name, **more)))
    os.replace(draft, request)
    until = time.monotonic() + 40
    while not answer.exists():
        assert time.monotonic() < until, f"the host did not {action} {name}"
        time.sleep(0.02)
    said = json.loads(answer.read_text())
    assert said["ok"], f"the host refused to {action} {name}: {said.get('why')}"
    return said


class Service:
    """The part of subprocess.Popen the test uses."""

    def __init__(self, name):
        self.name, self.over = name, False

    def send_signal(self, number):
        if not self.over:
            ask(SIGNALS[number.name], self.name)
            self.over = number.name in ("SIGTERM", "SIGKILL")

    def terminate(self):
        import signal
        self.send_signal(signal.SIGTERM)

    kill = terminate

    def poll(self):
        return 0 if self.over or not ask("running", self.name)["running"] else None

    def wait(self, timeout=None):
        until = time.monotonic() + (timeout or 40)
        while self.poll() is None:
            if time.monotonic() > until:
                raise subprocess.TimeoutExpired(self.name, timeout)
            time.sleep(0.1)
        return 0


def start(self, name, role, cfg, environ):
    """Takes the place of Installation.start. The service sees only its own folders under the installation."""
    cfg = dict(cfg, port=self.ports[name], dsn=self.dsn)
    values = dict(self.clean_environ(), **environ)
    values.pop("PATH")
    values["PYTHONPATH"] = "/app:/app/trial_tests:/app/domains/german:/app/domains/portuguese"
    if name == "mc":
        # The portal image is a production image and refuses to load without a strong key. This one is made up.
        values["PORTAL_SECRET_KEY"] = "made-up-for-the-trial-" + "0" * 42
    root = str(self.root)
    paths = {v for v in (*values.values(), *cfg.values()) if isinstance(v, str) and v.startswith(root + "/")}
    folders = {str(self.root / Path(p).relative_to(root).parts[0]) for p in paths}
    self.logs[name] = self.root / (name + ".log")
    self.logs[name].touch(mode=0o600)
    ask("start", name, role=role, cfg=cfg, environ=values, folders=sorted(folders), log=str(self.logs[name]),
        database=self.dsn.split()[0].partition("=")[2])
    self.children[name] = Service(name)


def pytest_collection_modifyitems(items):
    sys.modules["test_partner_tutor_end_to_end"].Installation.start = start
