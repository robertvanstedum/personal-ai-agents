#!/usr/bin/env python3
"""Make the folders docker-compose.partner-tutors.yml mounts: each service's own keys, settings and rights.

    set_up_partner_tutors.py --root <new empty folder> --environment prod --owner-id <the owner's portal number> --days 90

Run it as the user the services run as. It starts nothing and changes no service. The folder must be new or empty, so
it never replaces a key in use. Prints folder names and the day the rights end, never a secret. A right that ended or
was withdrawn is not renewed by this script: scripts/domain_api/tutor_rights.py renew --tutor <tutor> does that.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import names  # noqa: E402
from core.domain_api.provision import (provision_source_keys, provision_tutor_keys, provision_tutor_rights,  # noqa: E402
                                       require_key_root, write_private)

TUTORS = dict(german=8767, portuguese=8770)
# Chief of Staff answers on her tool listener: her own server can be held by a spoken turn.
HOSTS = dict(cos=['cos-scheduler', 8771], mc=['portal', 5001])


def set_up(root, *, environment, owner_id, days, other_partner_may_read, model='claude', installation='production', clock=time.time):
    root = require_key_root(root)
    root.mkdir(mode=0o700, exist_ok=True)
    if any(root.iterdir()):
        raise SystemExit('the folder is not empty; nothing was changed')
    where, ends = dict(environment=environment, installation=installation), clock() + days * 86400
    old = os.umask(0o077)
    made = Path(tempfile.mkdtemp(prefix='.making-', dir=root))
    try:
        for make in (provision_tutor_keys, provision_source_keys):
            make(made, principal=names.principal(), numeric_user_id=owner_id, **where)
        provision_tutor_rights(made, expires_at=ends, **where)

        def give(folder, *parts):
            for part in parts:
                shutil.copytree(made / part, root / folder / part, copy_function=shutil.copy2)
        for tutor in TUTORS:
            give(tutor, 'receivers/' + tutor, 'rights/' + tutor, 'source-callers/' + tutor)
            write_private(root / tutor / 'tutor.json', dict(where, language=tutor, owner_id=owner_id, model=model, hosts=HOSTS))
        for seat in HOSTS:
            give(seat, 'callers/' + seat, 'source-hosts/' + seat)
            write_private(root / seat / 'partner.json', dict(
                where, seat=seat, owner_id=owner_id, other_partner_may_read=other_partner_may_read,
                tutors={tutor: ['minimoi-' + tutor, port] for tutor, port in TUTORS.items()}))
            (root / (seat + '-state')).mkdir(mode=0o700)
    finally:
        shutil.rmtree(made)
        os.umask(old)
    return sorted(p.name for p in root.iterdir()), ends


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', required=True)
    parser.add_argument('--environment', required=True, choices=('staging', 'prod'))
    parser.add_argument('--owner-id', type=int, required=True)
    parser.add_argument('--days', type=int, required=True, help='how long the rights last, 1 to 90')
    parser.add_argument('--each-partner-alone', action='store_true', help="a partner does not see the other partner's saves")
    args = parser.parse_args(argv)
    if not 1 <= args.days <= 90 or args.owner_id < 1:
        raise SystemExit('--days is from 1 to 90 and --owner-id is a positive number')
    folders, ends = set_up(args.root, environment=args.environment, owner_id=args.owner_id, days=args.days,
                           other_partner_may_read=not args.each_partner_alone)
    print('made:', ' '.join(folders))
    print('rights end:', datetime.fromtimestamp(ends, timezone.utc).strftime('%d %B %Y'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
