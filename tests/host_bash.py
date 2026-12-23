"""The bash the release scripts need: the production host's is version 4 or later, macOS's own /bin/bash is 3.2.

Tests that run scripts/operations/deploy_scoped_release.sh start it with BASH, and skip where it is None."""
import os
import shutil
import subprocess


def _find():
    for path in (shutil.which("bash"), "/opt/homebrew/bin/bash", "/usr/local/bin/bash"):
        if path and os.path.exists(path) and subprocess.run([path, "-c", "((BASH_VERSINFO[0] >= 4))"]).returncode == 0:
            return path
    return None


BASH = _find()
REASON = "needs bash 4 or later, as on the production host"
