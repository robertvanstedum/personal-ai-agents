#!/usr/bin/env python3
"""Check a filled assessment form: every answer cites a source or says "not known yet" (core/partner_notes/form_check.py).

  scripts/check_filled_form.py path/to/filled_form.md
Exit codes: 0 clean, 1 findings (printed, one per line), 2 file unreadable.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.partner_notes.form_check import check  # noqa: E402


def main(argv=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        text = Path(args[0]).read_text(encoding="utf-8")
    except OSError as exc:
        print(f"unreadable: {exc.strerror}", file=sys.stderr)
        return 2
    found = check(text)
    for f in found:
        print(f"line {f.line}: {f.problem}: {f.row}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
