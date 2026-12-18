"""Forward an existing mirror refresh to the lead worker. No authority or document data."""
from pathlib import Path
import re
import os
import stat

class MirrorSignal:
    def __init__(self, directory, driver):
        self.path = Path(directory) / 'PLANNING_STATUS.txt'
        self.driver = driver
        self.last = None

    def after_pass(self):
        """Sample only on an existing host pass. A successful refresh retries missed events."""
        try:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 160:
                return False
            key = (info.st_dev,info.st_ino,info.st_mtime_ns)
            if key == self.last:
                return False
            with os.fdopen(os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK),'rb') as f:
                if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                    return False
                line = f.read(161)
        except OSError:
            return False
        if not re.fullmatch(rb'status=ok commit=[0-9a-f]{40} fetched=[0-9T:Z-]{20}\n?',line):
            return False
        self.driver.source_changed()
        self.last = key
        return True
