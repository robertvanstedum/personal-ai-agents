#!/usr/bin/env python3
"""Grant, renew or withdraw the partners' rights at the tutors on this host.

Run after provision_tutor_keys.py, with the same --root. A tutor refuses every
signed request until its rights exist, and again once they end. Production
needs --environment prod, spelled out. A right that ended or was withdrawn
comes back only with renew. --tutor names one tutor, for a folder that holds
only its keys. Prints key ids and states, never secrets.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.domain_api.provision import TUTOR_DOMAINS, provision_tutor_rights, withdraw_tutor_rights  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('grant', 'renew', 'withdraw'))
    parser.add_argument('--root', required=True, help='the private folder that holds receivers/')
    parser.add_argument('--environment', default='staging')
    parser.add_argument('--installation', default='production')
    parser.add_argument('--days', type=int, help='grant and renew: how long the rights last, 1 to 90')
    parser.add_argument('--tutor', choices=sorted(TUTOR_DOMAINS), help='only this tutor (default: both)')
    args = parser.parse_args(argv)
    where = dict(environment=args.environment, installation=args.installation,
                 domains=frozenset({args.tutor}) if args.tutor else TUTOR_DOMAINS)
    if args.action == 'withdraw':
        rows = withdraw_tutor_rights(args.root, **where)
        for row in rows:
            print(row['key_id'], row['state'])
        return 1 if any(row['state'] == 'unreadable' for row in rows) else 0
    if args.days is None or not 1 <= args.days <= 90:
        raise SystemExit(args.action + ' needs --days, from 1 to 90')
    for row in provision_tutor_rights(args.root, expires_at=time.time() + args.days * 86400,
                                      renew=args.action == 'renew', **where):
        print(row['key_id'], 'renewed' if args.action == 'renew' else 'granted' if row['written'] else 'already there, left alone')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
