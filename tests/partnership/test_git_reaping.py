"""Exercise real fetch in a disposable Linux subreaper, without changing pytest's process."""
import json
import os
import subprocess
import sys
from pathlib import Path


def test_refresh_leaves_no_orphans():
    import pytest
    if sys.platform != "linux":
        pytest.skip("requires Linux child subreaper")
    subprocess.run([sys.executable, __file__], check=True, timeout=30)


def commands_by_pid(trace):
    """The command line of every Git process in a trace2 event file, by process id.

    A zombie has no command line left in /proc, so a bare failure says only "(git)"."""
    commands = {}
    for line in trace.read_text().splitlines() if trace.exists() else ():
        event = json.loads(line)
        if event.get("event") == "start":
            commands[int(event["sid"].rsplit("-P", 1)[1], 16)] = event["argv"]
    return commands


def test_a_left_over_process_can_be_named(tmp_path):
    trace, settings = tmp_path / "trace.json", tmp_path / "gitconfig"
    settings.write_text(f"[trace2]\n\teventTarget = {trace}\n")
    child = subprocess.Popen(["git", "version"], stdout=subprocess.DEVNULL,
                             env={**os.environ, "GIT_CONFIG_GLOBAL": str(settings)})
    child.wait()
    assert commands_by_pid(trace)[child.pid][-1] == "version"


def probe(root):
    import ctypes
    import time
    from services.partnership_tasks.planning_studio import Repository

    remote, local = root / "remote", root / "local"
    subprocess.run(["git", "init", "-q", "-b", "main", remote], check=True)
    subprocess.run(["git", "-C", remote, "-c", "user.name=test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "seed", "--allow-empty"], check=True)
    subprocess.run(["git", "clone", "-q", "--no-local", remote, local], check=True)
    # Observe only application operations. A transport used by fixture clone can orphan Git.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    # Through a config file, because Repository drops GIT_TRACE* from the environment.
    trace, settings = root / "trace.json", root / "gitconfig"
    settings.write_text(f"[trace2]\n\teventTarget = {trace}\n")
    os.environ["GIT_CONFIG_GLOBAL"] = str(settings)
    repo = Repository(local, principal="test", environment="test", verify_private=lambda: True)
    # Force Git's loose-object sampling threshold even on a tiny repository.
    repo._git("config", "gc.auto", "1")
    repo._git("config", "gc.autoDetach", "true")
    import hashlib
    n = hits = 0
    while hits < 3:
        data = str(n).encode()
        n += 1
        if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest().startswith("17"):
            repo._git("hash-object", "-w", "--stdin", data=data)
            hits += 1
    for _ in range(3):
        repo._refresh()
    time.sleep(0.3)
    children = Path(f"/proc/self/task/{os.getpid()}/children").read_text().split()
    states = [Path(f"/proc/{pid}/stat").read_text().split()[1:3] for pid in children]
    for pid in children:
        os.waitpid(int(pid), 0)
    commands = commands_by_pid(trace)
    assert not states, [(state, commands.get(int(pid), "not traced")) for pid, state in zip(children, states)]


if __name__ == "__main__":
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    with tempfile.TemporaryDirectory() as tmp:
        probe(Path(tmp))
