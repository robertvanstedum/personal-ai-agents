#!/usr/bin/env python3
"""Print the board note for each initiative's PLAN.md, as JSON. Read-only: it holds no board key and writes nothing.

Chief of Staff runs this in an owner turn ("refresh the plan notes"), then saves or updates one board note per entry through its
bound ``cos_board`` tool, finding an earlier note by ``key``.
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.partner_notes import plan_note  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", required=True, help="the planning folder (the mirror), the one holding initiatives/")
    args = ap.parse_args(argv)
    print(json.dumps(plan_note.compose_all(args.root), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
