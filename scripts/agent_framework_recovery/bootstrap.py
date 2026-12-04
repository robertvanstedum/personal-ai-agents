"""Registry-blocked Python component bootstrap, not an OS network sandbox."""
import json
from pathlib import Path
import socket
import sys


def block_network(event, args):
    if event == 'socket.__new__' and len(args) > 1 and args[1] in (socket.AF_INET, socket.AF_INET6):
        raise PermissionError('fixture Python internet sockets disabled')
    if event in ('socket.getaddrinfo', 'subprocess.Popen', 'os.system'):
        raise PermissionError('fixture registry/process access disabled')


def main():
    repo, dsn, journal_path = sys.argv[1:]
    sys.addaudithook(block_network)
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.socket(family)
        except PermissionError:
            pass
        else:
            raise AssertionError('Python internet guard failed')
    sys.path.insert(0, repo)
    sys.path.insert(0, str(Path(repo)/'scripts/agent_framework_recovery'))
    from uuid import uuid4
    from core.minimoi_actions.installation import EpochPin, InstallationAuthority
    from core.minimoi_actions.context import ActionContractError
    from snapshot import database
    from services.partnership_tasks.journal import Journal
    journal = Journal(journal_path, result_schema='synthetic.bootstrap/1', clock=lambda:'synthetic', doc_dirs=('tasks',))
    assert journal.head()['seq'] == 0
    with database(dsn) as conn, conn.cursor() as cur:
        counts = {}
        for name in ('mc_action_grants','mc_action_receipts','mc_delegations','mc_task_operations','mc_installations','mc_runtime_enrollments'):
            cur.execute(f'SELECT count(*) FROM guild.{name}')  # fixed local identifiers only
            counts[name] = cur.fetchone()[0]
        assert all(v == 0 for v in counts.values())
    pin=EpochPin('fresh-synthetic-install','dev',str(uuid4()))
    authority=InstallationAuthority()
    with database(dsn) as conn:
        authority.initialize(conn,pin)
        authority.check(conn,pin)
        try:
            authority.check(conn,pin,execute=True)
        except ActionContractError as exc:
            assert str(exc)=='installation_quarantined'
        else:
            raise AssertionError('fresh installation executed without activation')
    print(json.dumps({'schema':'minimoi.component-bootstrap.v1','status':'PASS',
        'fresh_installation_quarantined':True,'fresh_epoch':pin.epoch,'fresh_private_stores_empty':counts, 'python_registry_access':'DENIED',
        'native_database_transport':'explicit private Unix socket',
        'os_level_network_isolation':'BLOCKED; Python audit cannot constrain native extensions',
        'upstream_offline_rebuild':'BLOCKED; uses retained installed runtime, no package install/rebuild'}))


if __name__ == '__main__':
    main()
