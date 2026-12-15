"""Exercise real fetch in a disposable Linux subreaper, without changing pytest's process."""
import subprocess
import sys
from pathlib import Path


def test_refresh_leaves_no_orphans():
    import pytest
    if sys.platform != "linux":
        pytest.skip("requires Linux child subreaper")
    subprocess.run([sys.executable, __file__], check=True, timeout=30)


def probe(root):
    import ctypes
    import os
    import time
    from services.partnership_tasks.planning_studio import Repository

    remote, local = root / "remote", root / "local"
    subprocess.run(["git", "init", "-q", "-b", "main", remote], check=True)
    subprocess.run(["git", "-C", remote, "-c", "user.name=test", "-c", "user.email=test@example.org",
                    "commit", "-qm", "seed", "--allow-empty"], check=True)
    subprocess.run(["git", "clone", "-q", "--no-local", remote, local], check=True)
    # Observe only application operations. A transport used by fixture clone can orphan Git.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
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
    assert not states, states


if __name__ == "__main__":
    import tempfile
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    with tempfile.TemporaryDirectory() as tmp:
        probe(Path(tmp))
