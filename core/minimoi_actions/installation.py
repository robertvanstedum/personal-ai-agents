"""Trusted installation controls and borrowed-transaction epoch admission.

Pins come from independently retained operator configuration, never caller JSON
or automatic database discovery. This is not authentication. All methods borrow
an existing non-autocommit connection and never commit. Lock before duty, grant
and receipt rows. Rotation callers must first contain old external/file writers;
a database row cannot fence another restored database or an external credential.
"""
from dataclasses import dataclass
from uuid import UUID
from .context import ActionContractError


@dataclass(frozen=True)
class EpochPin:
    installation: str
    environment: str
    epoch: str

    def __post_init__(self):
        if (not isinstance(self.installation, str) or not self.installation.strip()
                or len(self.installation) > 200 or self.environment not in ('dev', 'prod')):
            raise ValueError('invalid installation scope')
        object.__setattr__(self, 'epoch', str(UUID(str(self.epoch))))


def _transaction(conn):
    if conn.autocommit:
        raise ValueError('epoch authority requires a borrowed transaction')


class InstallationAuthority:
    def check(self, conn, pin, *, execute=False):
        _transaction(conn)
        with conn.cursor() as cur:
            cur.execute('''SELECT restore_epoch::text,active FROM guild.mc_installations
                WHERE installation=%s AND environment=%s FOR UPDATE''',
                        (pin.installation, pin.environment))
            row = cur.fetchone()
            if not row or row[0] != pin.epoch:
                raise ActionContractError('installation_epoch_stale')
            if execute and not row[1]:
                raise ActionContractError('installation_quarantined')

    def initialize(self, conn, pin):
        _transaction(conn)
        with conn.cursor() as cur:
            cur.execute('''INSERT INTO guild.mc_installations (installation,environment,restore_epoch)
                VALUES (%s,%s,%s)''', (pin.installation,pin.environment,pin.epoch))
            cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (%s,%s,%s)',
                        (pin.installation,pin.environment,pin.epoch))

    def rotate(self, conn, current, successor):
        if (current.installation,current.environment) != (successor.installation,successor.environment):
            raise ValueError('rotation cannot change installation scope')
        self.check(conn,current)
        with conn.cursor() as cur:
            # Unique history forbids reuse of a known old epoch, including current.
            cur.execute('INSERT INTO guild.mc_installation_epochs VALUES (%s,%s,%s)',
                        (successor.installation,successor.environment,successor.epoch))
            cur.execute('''UPDATE guild.mc_installations SET restore_epoch=%s,active=false
                WHERE installation=%s AND environment=%s''',
                        (successor.epoch,successor.installation,successor.environment))

    def activate(self, conn, pin):
        self.check(conn,pin)
        with conn.cursor() as cur:
            cur.execute('UPDATE guild.mc_installations SET active=true WHERE installation=%s AND environment=%s',
                        (pin.installation,pin.environment))

    def check_grant(self, conn, pin, grant_id, principal):
        self.check(conn,pin,execute=True)
        with conn.cursor() as cur:
            cur.execute('''SELECT e.restore_epoch::text FROM guild.mc_grant_epochs e
                JOIN guild.mc_action_grants g ON g.grant_id=e.grant_id
                WHERE e.grant_id=%s AND e.installation=%s AND e.environment=%s
                 AND g.environment=%s AND g.principal_id=%s''',
                        (grant_id,pin.installation,pin.environment,pin.environment,principal))
            if cur.fetchone() != (pin.epoch,):
                raise ActionContractError('grant_epoch_stale_or_unbound')
        # Original GrantStore still MUST check policy/revocation/expiry/exact intent.

    def issue_grant(self, conn, pin, store, definition):
        self.check(conn,pin,execute=True)
        if definition.environment != pin.environment:
            raise ActionContractError('grant_epoch_scope')
        with conn.cursor() as cur:
            # Serialize legacy issuance too; no retroactive stamp after a concurrent insert.
            # Caller SQL/lock timeout bounds this transitional global grant-table lock.
            cur.execute('LOCK TABLE guild.mc_action_grants IN SHARE ROW EXCLUSIVE MODE')
            cur.execute('SELECT 1 FROM guild.mc_action_grants WHERE grant_id=%s', (definition.grant_id,))
            if cur.fetchone():
                self.check_grant(conn,pin,definition.grant_id,definition.principal_id)
            result = store.issue(conn,definition)
            # Existing grant issuers must use this wrapper for enrolled scope. A
            # concurrent legacy issuer with the same ID is excluded by requiring
            # provenance for any existing grant; legacy issuers must be drained.
            cur.execute('''INSERT INTO guild.mc_grant_epochs VALUES (%s,%s,%s,%s)
                ON CONFLICT DO NOTHING''',
                        (definition.grant_id,pin.installation,pin.environment,pin.epoch))
            self.check_grant(conn,pin,definition.grant_id,definition.principal_id)
            return result


AUTHORITY = InstallationAuthority()
