"""Observed capabilities, separate from assignment, credentials and grants.

Only a trusted independent observer may record evidence. No ingress, worker
self-certification, automatic activation or provider qualification is supplied.
The caller retains the evidence bytes at evidence_ref and verifies its observer
and exact runtime/configuration. Synthetic isolation evidence must use a distinct
profile from a real-provider trial. A record is scoped to one exact Subject.

All APIs borrow a transaction; journal precedes installation, enrollment/binding,
qualification then effect locks. Revalidation never acquires a task journal.
"""
from dataclasses import asdict
from datetime import timedelta
import hashlib
import json
import re

from .context import ActionContractError, _identifier, _aware
from .enrollment import Subject
from .installation import InstallationAuthority


def _require(ok):
    if not ok:
        raise ActionContractError('qualification_unavailable')


class QualificationStore:
    def __init__(self):
        self.installations=InstallationAuthority()

    def record(self,conn,pin,subject,*,profile,runtime_digest,observer,evidence_ref,
               evidence,observed_at,expires_at,observation_only=False):
        """Privileged observer import; this method does not perform the trial.

        Immutable create-only reference. Evidence is hashed, not logged or stored
        in this authority table. Caller must retain exact evidence durably before
        importing it, and never import a worker's unverified success assertion.
        """
        _require(type(subject) is Subject and type(observation_only) is bool)
        _require(all(_identifier(x) for x in (profile,observer,evidence_ref)))
        _require(observer not in (subject.actor_id,subject.runtime_id,subject.session_key))
        _require(type(runtime_digest) is str and re.fullmatch('[0-9a-f]{64}',runtime_digest))
        _require(type(evidence) is bytes and 0<len(evidence)<=4*1024*1024)
        _require(_aware(observed_at) and _aware(expires_at)
                 and observed_at<expires_at<=observed_at+timedelta(hours=1))
        _require(not observation_only or subject.role=='verifier')
        self.installations.check(conn,pin,execute=not observation_only)
        with conn.cursor() as cur:
            cur.execute('SELECT clock_timestamp()')
            now=cur.fetchone()[0]
            _require(observed_at<=now<expires_at)
            cur.execute('''INSERT INTO guild.mc_observed_qualifications
                (qualification_ref,installation,environment,restore_epoch,subject,
                 profile,runtime_digest,observer,evidence_ref,evidence_sha256,
                 observed_at,expires_at,observation_only)
                VALUES (%s,%s,%s,%s,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (subject.qualification_ref,pin.installation,pin.environment,pin.epoch,
                 json.dumps(asdict(subject),sort_keys=True),profile,runtime_digest,
                 observer,evidence_ref,hashlib.sha256(evidence).hexdigest(),
                 observed_at,expires_at,observation_only))

    def check(self,conn,pin,subject,*,profile,runtime_digest,mode='execute'):
        """Requirements come from trusted route configuration, never worker JSON.

        Runtime digest covers the adapter/image/configuration expected by that
        route. Current assignment, credentials and grant checks remain mandatory.
        """
        _require(type(subject) is Subject and mode in ('execute','reconcile'))
        _require(mode!='reconcile' or subject.role=='verifier')
        _require(_identifier(profile) and type(runtime_digest) is str
                 and re.fullmatch('[0-9a-f]{64}',runtime_digest))
        self.installations.check(conn,pin,execute=mode=='execute')
        with conn.cursor() as cur:
            cur.execute('''SELECT subject,profile,runtime_digest,expires_at,
                observation_only,revoked_at FROM guild.mc_observed_qualifications
                WHERE qualification_ref=%s AND installation=%s AND environment=%s
                 AND restore_epoch=%s FOR UPDATE''',
                (subject.qualification_ref,pin.installation,pin.environment,pin.epoch))
            row=cur.fetchone()
            cur.execute('SELECT clock_timestamp()')
            now=cur.fetchone()[0]
            _require(row is not None and row[0]==asdict(subject) and row[1]==profile
                     and row[2]==runtime_digest and row[3]>now and row[5] is None)
            _require(not row[4] or mode=='reconcile')
            return True

    def revoke(self,conn,pin,qualification_ref):
        self.installations.check(conn,pin,execute=False)
        with conn.cursor() as cur:
            cur.execute('''UPDATE guild.mc_observed_qualifications
                SET revoked_at=COALESCE(revoked_at,clock_timestamp())
                WHERE qualification_ref=%s AND installation=%s AND environment=%s
                 AND restore_epoch=%s RETURNING qualification_ref''',
                (qualification_ref,pin.installation,pin.environment,pin.epoch))
            _require(cur.fetchone() is not None)
