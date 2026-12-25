"""Optional Dev post-refresh hook. Export only a fixed pulse to a dedicated directory."""
import os
from pathlib import Path
import re
import stat
import tempfile


def emit(root):
    root = Path(root)
    dest = root / 'wake-notice'
    # The operator must pre-create this separate directory. Never mount the tree.
    if not root.is_absolute() or root.resolve() != root or dest.is_symlink():
        raise ValueError('invalid signal root')
    mode = dest.stat()
    if not stat.S_ISDIR(mode.st_mode) or mode.st_uid != os.geteuid() or mode.st_mode & 0o022:
        raise PermissionError('unsafe signal directory')
    path = root / 'tree' / 'PLANNING_STATUS.txt'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            return False
        if not re.fullmatch(rb'status=ok commit=[0-9a-f]{40} fetched=[0-9T:Z-]{20}\n?', src.read(161)):
            return False
    with tempfile.NamedTemporaryFile(dir=dest,delete=False) as f:
        try:
            f.write(b'refresh\n')
            f.flush()
            os.fchmod(f.fileno(),0o644)
            os.replace(f.name, dest / 'refresh')
        finally:
            Path(f.name).unlink(missing_ok=True)
    return True


if __name__ == '__main__':
    if os.environ.get('MINIMOI_ENV') != 'staging':
        raise SystemExit('staging only')
    emit(os.environ['MINIMOI_PLANNING_ROOT'])
