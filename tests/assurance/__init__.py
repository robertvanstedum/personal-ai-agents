# Isolated tests for the sealed offline assurance checker.
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1].parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
