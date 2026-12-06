#!/usr/bin/env python3
"""Write, or send, a partner's daily note to the owner from the plan files (core/partner_notes).

  scripts/partner_daily_note.py --partner cos --root /opt/minimoi/planning/tree --state /opt/minimoi/data/plan-watch
  scripts/partner_daily_note.py --partner mc --root PLANNING_TREE --state DIR --send

Without --send the note is printed and nothing is recorded or sent. With --send it goes to the owner only, through core.owner_telegram
(a test file on every host that is not production), and the changes are recorded as seen only if the send succeeded.
Exit codes: 0 ok, 1 sent but not confirmed, 2 refused (reason on stderr).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import owner_telegram  # noqa: E402
from core.partner_notes import daily_note, plan_watch  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--partner", required=True, choices=plan_watch.PARTNERS)
    p.add_argument("--root", required=True, help="the planning mirror (read only)")
    p.add_argument("--state", required=True, help="folder for this partner's last-seen record")
    p.add_argument("--send", action="store_true")
    args = p.parse_args(argv)
    try:
        send = owner_telegram.from_environ(partner=args.partner).send if args.send else None
        result = daily_note.run(args.partner, args.root, args.state, send=send)
    except plan_watch.WatchRefused as exc:
        print(exc.code, file=sys.stderr)
        return 2
    print(result["text"] if not args.send else json.dumps({k: v for k, v in result.items() if k != "text"}))
    return 0 if (not args.send or result["sent"]) else 1


if __name__ == "__main__":
    sys.exit(main())
