"""Shared seat/card and parent-session authority, not work authorization.

Trusted authenticated owner/issuer composition supplies pin, principal, readable
scopes and installed routes; never accept those from model arguments. All APIs
borrow READ COMMITTED transactions, lock installation -> seat -> session, and
never commit. Plaintext credentials are returned once, only by enrollment.
Cutover records intent; legacy consumers remain unsafe until their guards land.
"""
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
import hashlib
import json
import re
import secrets
from uuid import UUID

from .context import ActionContractError
from .installation import InstallationAuthority


def need(ok, code='agent_directory_invalid'):
    if not ok:
        raise ActionContractError(code)


def ident(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value) is not None


def uuid(value):
    try:
        need(type(value) is str and str(UUID(value)) == value)
    except (ValueError, AttributeError):
        raise ActionContractError('agent_directory_invalid') from None
    return value


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()


def transaction(conn):
    need(not conn.autocommit, 'agent_directory_transaction_required')
    with conn.cursor() as cur:
        cur.execute('SHOW transaction_isolation')
        need(cur.fetchone()[0]=='read committed','agent_directory_isolation_required')


def cutover_required(conn,environment,installation=None):
    """Compatibility marker; legacy unpinned callers require drained cutover.

    This is not exclusion against an old binary or already-running unpinned
    transaction. Operator must drain those before marker activation.
    """
    transaction(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('guild.mc_agent_directory_cutovers')")
        if cur.fetchone()[0] is None:return False
        cur.execute('SELECT 1 FROM guild.mc_agent_directory_cutovers WHERE environment=%s'
                    + (' AND installation=%s' if installation is not None else '')+' LIMIT 1',
                    (environment,installation) if installation is not None else (environment,))
        return cur.fetchone() is not None


def parent_links_installed(conn):
    with conn.cursor() as cur:
        cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_attribute WHERE attrelid=to_regclass('guild.mc_runtime_enrollments')
                       AND attname='parent_enrollment_session_id' AND NOT attisdropped)""")
        return cur.fetchone()[0]


@dataclass(frozen=True)
class Card:
    label: str
    family: str
    execution_mode: str
    transport_ref: str
    profile_ref: str
    host_ref: str
    work_kinds: tuple[str,...]
    operations: tuple[str,...]
    scopes: tuple[str,...]

    def __post_init__(self):
        need(type(self.label) is str and 0<len(self.label)<=128 and not any(ord(c)<32 for c in self.label))
        need(all(ident(v) for v in (self.family,self.transport_ref,self.profile_ref,self.host_ref)))
        need(self.execution_mode in ('managed_session','bounded_job','enrolled_workbench'))
        for values in (self.work_kinds,self.operations,self.scopes):
            need(type(values) is tuple and 0<len(values)<=64 and len(set(values))==len(values)
                 and all(ident(v) for v in values))
        need(set(self.work_kinds)<={'agent_request','task'})


@dataclass(frozen=True)
class InstalledRoute:
    transport_ref: str
    profile_ref: str
    work_kinds: tuple[str,...]
    operations: tuple[str,...]
    operation_kinds: tuple[tuple[str,str],...]

    def __post_init__(self):
        need(ident(self.transport_ref) and ident(self.profile_ref))
        for values in (self.work_kinds,self.operations):
            need(type(values) is tuple and 0<len(values)<=64 and len(set(values))==len(values)
                 and all(ident(v) for v in values))
        need(set(self.work_kinds)<={'agent_request','task'})
        need(type(self.operation_kinds) is tuple and 0<len(self.operation_kinds)<=128
             and all(type(p) is tuple and len(p)==2 and p[0] in self.work_kinds and p[1] in self.operations for p in self.operation_kinds)
             and len(set(self.operation_kinds))==len(self.operation_kinds)
             and {p[1] for p in self.operation_kinds}==set(self.operations))


@dataclass(frozen=True,repr=False)
class SessionIdentity:
    enrollment_session_id: str
    installation: str
    environment: str
    restore_epoch: str
    principal: str
    seat_id: str
    card_revision: int
    runtime_id: str
    instance_id: str
    session_key: str
    host_reference: str
    observation_only: bool


@dataclass(frozen=True,repr=False)
class IssuedSession:
    identity: SessionIdentity
    token: str
    expires_at: datetime


class AgentDirectory:
    def __init__(self, installed_routes):
        routes=tuple(installed_routes)
        need(0<len(routes)<=256 and all(type(r) is InstalledRoute for r in routes))
        self.routes={(r.transport_ref,r.profile_ref):r for r in routes}
        need(len(self.routes)==len(routes))

    def _begin(self,conn,pin,principal,*,execute):
        need(ident(principal));transaction(conn)
        InstallationAuthority().check(conn,pin,execute=execute)

    @staticmethod
    def _scope(pin,principal):
        return pin.installation,pin.environment,principal

    def _supported(self,card):
        need(type(card) is Card)
        route=self.routes.get((card.transport_ref,card.profile_ref))
        need(route is not None and set(card.work_kinds)<=set(route.work_kinds)
             and set(card.operations)<=set(route.operations),'agent_transport_unsupported')

    def _request(self,cur,pin,principal,request_id,body):
        uuid(request_id)
        dg=digest(dict(epoch=pin.epoch,body=body))
        cur.execute('SELECT digest,result FROM guild.mc_agent_directory_requests WHERE installation=%s AND environment=%s AND principal_id=%s AND request_id=%s',
                    self._scope(pin,principal)+(request_id,))
        old=cur.fetchone()
        if old:
            need(old[0]==dg,'agent_request_reused')
            return dg,old[1]
        return dg,None

    def _record(self,cur,pin,principal,rid,dg,result):
        cur.execute('INSERT INTO guild.mc_agent_directory_requests VALUES(%s,%s,%s,%s,%s,%s::jsonb)',
                    self._scope(pin,principal)+(rid,dg,json.dumps(result)))
        return result

    def _seat(self,cur,pin,principal,seat):
        need(ident(seat))
        cur.execute('SELECT card_revision,version,enabled FROM guild.mc_agent_seats WHERE installation=%s AND environment=%s AND principal_id=%s AND seat_id=%s FOR UPDATE',
                    self._scope(pin,principal)+(seat,))
        return cur.fetchone()

    def _card(self,cur,pin,principal,seat,revision):
        need(type(revision) is int and 0<revision<2**63)
        cur.execute('SELECT card,digest FROM guild.mc_agent_seat_cards WHERE installation=%s AND environment=%s AND principal_id=%s AND seat_id=%s AND revision=%s',
                    self._scope(pin,principal)+(seat,revision))
        row=cur.fetchone();need(row is not None,'agent_card_missing')
        need(digest(row[0])==row[1],'agent_card_corrupt')
        doc=dict(row[0])
        for key in ('work_kinds','operations','scopes'):doc[key]=tuple(doc[key])
        return Card(**doc),row[1]

    def put_card(self,conn,pin,principal,seat,card,*,request_id,expected_version):
        self._supported(card);need(type(expected_version) is int and 0<=expected_version<2**63-1)
        self._begin(conn,pin,principal,execute=True)
        with conn.cursor() as cur:
            dg,replay=self._request(cur,pin,principal,request_id,dict(op='put_card',seat=seat,card=asdict(card),expected=expected_version))
            if replay is not None:return replay
            old=self._seat(cur,pin,principal,seat)
            need((old[1] if old else 0)==expected_version,'agent_version_changed')
            revision=old[0]+1 if old else 1;version=expected_version+1
            need(revision<2**63,'agent_revision_exhausted')
            if old:
                cur.execute('UPDATE guild.mc_agent_seats SET card_revision=%s,version=%s WHERE installation=%s AND environment=%s AND principal_id=%s AND seat_id=%s',
                            (revision,version)+self._scope(pin,principal)+(seat,))
            else:
                cur.execute('INSERT INTO guild.mc_agent_seats VALUES(%s,%s,%s,%s,%s,%s,true)',self._scope(pin,principal)+(seat,revision,version))
            cd=digest(asdict(card))
            cur.execute('INSERT INTO guild.mc_agent_seat_cards VALUES(%s,%s,%s,%s,%s,%s::jsonb,%s)',
                        self._scope(pin,principal)+(seat,revision,json.dumps(asdict(card)),cd))
            return self._record(cur,pin,principal,request_id,dg,dict(seat_id=seat,card_revision=revision,version=version,digest=cd))

    def set_enabled(self,conn,pin,principal,seat,*,enabled,request_id,expected_version):
        need(type(enabled) is bool and type(expected_version) is int and 0<expected_version<2**63-1)
        self._begin(conn,pin,principal,execute=enabled)
        with conn.cursor() as cur:
            dg,replay=self._request(cur,pin,principal,request_id,dict(op='enabled',seat=seat,enabled=enabled,expected=expected_version))
            if replay is not None:return replay
            row=self._seat(cur,pin,principal,seat)
            need(row is not None and row[1]==expected_version,'agent_version_changed')
            cur.execute('UPDATE guild.mc_agent_seats SET enabled=%s,version=version+1 WHERE installation=%s AND environment=%s AND principal_id=%s AND seat_id=%s',
                        (enabled,)+self._scope(pin,principal)+(seat,))
            # Disabling is permanent for existing sessions, even after re-enable.
            if not enabled:
                cur.execute('UPDATE guild.mc_runtime_sessions SET enrollment_revoked_at=COALESCE(enrollment_revoked_at,clock_timestamp()) WHERE installation=%s AND environment=%s AND principal_id=%s AND seat_id=%s',self._scope(pin,principal)+(seat,))
            return self._record(cur,pin,principal,request_id,dg,dict(seat_id=seat,enabled=enabled,version=expected_version+1))

    def read_card(self,conn,pin,principal,seat,revision,*,read_scopes):
        self._begin(conn,pin,principal,execute=False)
        with conn.cursor() as cur:
            card,cd=self._card(cur,pin,principal,seat,revision)
            need(set(card.scopes)<=set(read_scopes),'agent_scope_unavailable')
            return dict(seat_id=seat,card_revision=revision,digest=cd,card=asdict(card))

    def list_seats(self,conn,pin,principal,*,read_scopes,after='',limit=50):
        need(type(limit) is int and 1<=limit<=100 and (after=='' or ident(after)))
        self._begin(conn,pin,principal,execute=False)
        with conn.cursor() as cur:
            cur.execute('''SELECT s.seat_id,s.card_revision,s.version,s.enabled,c.card,c.digest
                FROM guild.mc_agent_seats s JOIN guild.mc_agent_seat_cards c USING(installation,environment,principal_id,seat_id)
                WHERE s.installation=%s AND s.environment=%s AND s.principal_id=%s AND c.revision=s.card_revision
                AND s.seat_id>%s AND c.card->'scopes' <@ %s::jsonb ORDER BY s.seat_id LIMIT %s''',
                self._scope(pin,principal)+(after,json.dumps(list(read_scopes)),limit+1))
            rows=cur.fetchall()
            return dict(items=[dict(seat_id=r[0],card_revision=r[1],version=r[2],enabled=r[3],card=r[4],digest=r[5]) for r in rows[:limit]],
                        next_after=rows[limit-1][0] if len(rows)>limit else None)

    def resolve(self,conn,pin,principal,seat,revision,*,work_kind,operation,read_scopes,execute=True):
        need(type(execute) is bool)
        self._begin(conn,pin,principal,execute=execute)
        with conn.cursor() as cur:
            row=self._seat(cur,pin,principal,seat)
            need(row is not None and row[2] and row[0]==revision,'agent_not_current')
            card,cd=self._card(cur,pin,principal,seat,revision);self._supported(card)
            route=self.routes[(card.transport_ref,card.profile_ref)]
            need(set(card.scopes)<=set(read_scopes) and work_kind in card.work_kinds and operation in card.operations
                 and (work_kind,operation) in route.operation_kinds,'agent_operation_unsupported')
            return dict(seat_id=seat,card_revision=revision,digest=cd,transport_ref=card.transport_ref,
                        profile_ref=card.profile_ref,declared_support=True,qualification='not_checked',availability='unknown')

    def _session(self,cur,pin,principal,sid):
        uuid(sid)
        cur.execute('SELECT seat_id FROM guild.mc_runtime_sessions WHERE enrollment_session_id=%s AND installation=%s AND environment=%s AND principal_id=%s',
                    (sid,)+self._scope(pin,principal))
        found=cur.fetchone();need(found is not None,'agent_session_unavailable')
        seat=self._seat(cur,pin,principal,found[0])
        cur.execute('''SELECT restore_epoch::text,seat_id,card_revision,runtime_id,instance_id,session_key,host_reference,
             enrollment_expires_at,enrollment_revoked_at,enrollment_token_sha256,enrollment_observation_only FROM guild.mc_runtime_sessions
             WHERE enrollment_session_id=%s AND installation=%s AND environment=%s AND principal_id=%s FOR UPDATE''',
             (sid,)+self._scope(pin,principal))
        row=cur.fetchone();need(row is not None,'agent_session_unavailable')
        return seat,row

    @staticmethod
    def _now(cur):
        cur.execute('SELECT clock_timestamp()');return cur.fetchone()[0]

    def _live(self,cur,pin,principal,sid,seat,row,*,execute=True):
        need(not execute or not row[10],'agent_observation_only')
        card,_=self._card(cur,pin,principal,row[1],row[2]);self._supported(card)
        need(card.host_ref==row[6],'agent_session_unavailable')
        now=self._now(cur)
        need(seat is not None and seat[2] and seat[0]==row[2] and row[0]==pin.epoch
             and row[8] is None and row[7]>now,'agent_session_unavailable')
        return SessionIdentity(sid,pin.installation,pin.environment,pin.epoch,principal,row[1],row[2],row[3],row[4],row[5],row[6],row[10])

    def enroll(self,conn,pin,principal,seat,revision,*,session_id,runtime_id,instance_id,session_key,host_reference,expires_at,observation_only=False):
        """Trusted runtime authentication required before calling. No token replay."""
        need(type(observation_only) is bool)
        uuid(session_id);need(all(ident(v) for v in (runtime_id,instance_id,session_key,host_reference)))
        self._begin(conn,pin,principal,execute=not observation_only)
        with conn.cursor() as cur:
            row=self._seat(cur,pin,principal,seat)
            need(row is not None and row[2] and row[0]==revision,'agent_not_current')
            card,_=self._card(cur,pin,principal,seat,revision);self._supported(card)
            need(card.host_ref==host_reference,'agent_host_mismatch')
            now=self._now(cur)
            need(isinstance(expires_at,datetime) and expires_at.utcoffset() is not None and now<expires_at<=now+timedelta(hours=1),'agent_expiry_invalid')
            token=secrets.token_urlsafe(32);hashed=hashlib.sha256(token.encode()).hexdigest()
            cur.execute('''INSERT INTO guild.mc_runtime_sessions
                (environment,runtime_id,session_key,principal_id,actor_id,enrollment_session_id,installation,restore_epoch,
                 seat_id,card_revision,instance_id,host_reference,enrollment_token_sha256,enrolled_at,enrollment_expires_at,enrollment_observation_only)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING enrollment_session_id''',
                (pin.environment,runtime_id,session_key,principal,seat,session_id,pin.installation,pin.epoch,
                 seat,revision,instance_id,host_reference,hashed,now,expires_at,observation_only))
            need(cur.fetchone() is not None,'agent_session_already_exists')
            identity=self.authenticate(conn,pin,principal,session_id,token,expected_seat=seat,expected_revision=revision,execute=not observation_only)
            return IssuedSession(identity,token,expires_at)

    def authenticate(self,conn,pin,principal,session_id,token,*,expected_seat,expected_revision,execute=True):
        need(type(execute) is bool)
        need(type(token) is str and 1<=len(token)<=256,'agent_session_unavailable')
        need(ident(expected_seat) and type(expected_revision) is int and 0<expected_revision<2**63,'agent_session_unavailable')
        self._begin(conn,pin,principal,execute=execute)
        with conn.cursor() as cur:
            seat,row=self._session(cur,pin,principal,session_id)
            need(row[1]==expected_seat and row[2]==expected_revision and secrets.compare_digest(row[9],hashlib.sha256(token.encode()).hexdigest()),'agent_session_unavailable')
            return self._live(cur,pin,principal,session_id,seat,row,execute=execute)

    def check_session(self,conn,pin,principal,session_id,*,runtime_id,instance_id,
                      session_key,seat_id,execute=True,work_kind=None):
        """Trusted service lifecycle recheck, never bearer authentication.

        Caller already authenticated ingress and retained this immutable parent
        UUID. No public identifier alone authenticates a caller.
        """
        need(type(execute) is bool)
        need(work_kind is None or work_kind in ('agent_request','task'))
        self._begin(conn,pin,principal,execute=execute)
        with conn.cursor() as cur:
            seat,row=self._session(cur,pin,principal,session_id)
            need((row[1],row[3],row[4],row[5])==(seat_id,runtime_id,instance_id,session_key),
                 'agent_session_unavailable')
            if work_kind is not None:
                card,_=self._card(cur,pin,principal,row[1],row[2])
                need(work_kind in card.work_kinds,'agent_operation_unsupported')
            identity=self._live(cur,pin,principal,session_id,seat,row,execute=execute)
            return identity,row[7]

    def renew(self,conn,pin,principal,session_id,token,*,expected_expiry,expires_at):
        self._begin(conn,pin,principal,execute=True)
        need(type(token) is str and 1<=len(token)<=256,'agent_session_unavailable')
        with conn.cursor() as cur:
            seat,row=self._session(cur,pin,principal,session_id)
            need(secrets.compare_digest(row[9],hashlib.sha256(token.encode()).hexdigest()),'agent_session_unavailable')
            self._live(cur,pin,principal,session_id,seat,row);now=self._now(cur)
            need(isinstance(expires_at,datetime) and expires_at.utcoffset() is not None and now<expires_at<=now+timedelta(hours=1),'agent_expiry_invalid')
            if row[7]==expires_at:return expires_at
            need(row[7]==expected_expiry and expires_at>row[7],'agent_session_version_changed')
            cur.execute('UPDATE guild.mc_runtime_sessions SET enrollment_expires_at=%s WHERE enrollment_session_id=%s',(expires_at,session_id))
            return expires_at

    def revoke(self,conn,pin,principal,session_id):
        self._begin(conn,pin,principal,execute=False)
        with conn.cursor() as cur:
            self._session(cur,pin,principal,session_id)
            cur.execute('UPDATE guild.mc_runtime_sessions SET enrollment_revoked_at=COALESCE(enrollment_revoked_at,clock_timestamp()) WHERE enrollment_session_id=%s', (session_id,))
        return dict(enrollment_session_id=session_id,revoked=True)

    def activate_cutover(self,conn,pin,*,legacy_drained=False):
        """Trusted owner only: drain old binaries/transactions before activation."""
        need(legacy_drained is True,'agent_legacy_drain_required')
        transaction(conn);InstallationAuthority().check(conn,pin,execute=True)
        with conn.cursor() as cur:
            cur.execute('INSERT INTO guild.mc_agent_directory_cutovers(installation,environment,activated_epoch) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING',
                        (pin.installation,pin.environment,pin.epoch))
        return dict(installation=pin.installation,environment=pin.environment,unified_admission_required=True)

    def require_unified(self,conn,pin):
        transaction(conn);InstallationAuthority().check(conn,pin,execute=False)
        with conn.cursor() as cur:
            cur.execute('SELECT 1 FROM guild.mc_agent_directory_cutovers WHERE installation=%s AND environment=%s',(pin.installation,pin.environment))
            return cur.fetchone() is not None
