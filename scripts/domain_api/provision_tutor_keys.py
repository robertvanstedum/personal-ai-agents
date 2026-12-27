#!/usr/bin/env python3
"""Write the four staging tutor keys into private folders. Local setup only.

Does not push, deploy or write production keys. Refuses a path inside data/.
Refuses an existing unmatched file. Prints key ids and paths, never secrets.
Principal and numeric owner id are required.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.domain_api.provision import provision_tutor_keys  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True,
                        help='private folder for callers/ and receivers/; refused if it is inside data/')
    parser.add_argument('--environment', default='staging')
    parser.add_argument('--installation', default='production')
    parser.add_argument('--principal', required=True)
    parser.add_argument('--numeric-user-id', type=int, required=True)
    args = parser.parse_args(argv)
    if args.environment == 'prod':
        raise SystemExit('this script does not write production keys')
    rows = provision_tutor_keys(
        args.root, environment=args.environment, installation=args.installation,
        principal=args.principal, numeric_user_id=args.numeric_user_id)
    for row in rows:
        print(row['key_id'], row['caller'], row['receiver'])
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
