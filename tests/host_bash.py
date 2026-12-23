"""The bash the release scripts need: 5, as Linux hosts have. macOS's own /bin/bash is 3.2, which has no associative
arrays and calls an empty array unset.

Tests that run scripts/operations/deploy_scoped_release.sh, or a block of it, use BASH, and skip where it is None."""
import os
import shutil
import subprocess


def _find():
    for path in (shutil.which("bash"), "/opt/homebrew/bin/bash", "/usr/local/bin/bash"):
        if path and os.path.exists(path) and subprocess.run([path, "-c", "((BASH_VERSINFO[0] >= 5))"]).returncode == 0:
            return path
    return None


BASH = _find()
REASON = "needs bash 5; macOS's own is 3.2"
