"""Recover only operator-bound, exact planning requests from the lead's own work login."""
from contextlib import contextmanager
import logging
from uuid import UUID

from native_coordination import transaction
from .planning_wait import Request
from .work_gate import WorkGate


class ReviewAccess:
    def __init__(self, dsn, principal, lead):
        if lead not in ('mc','cos') or not principal:
            raise ValueError('expected a lead and principal')
        self._dsn, self.principal, self.lead = dsn, principal, lead
        self.gate = WorkGate(lead, self.binding, self.execute, self.page)

    def _grants(self):
        with transaction(self._dsn) as cur:
            cur.execute("""SELECT work_id,request_id,request_data,bound_micros
                        FROM work_threads.planning_grants('staging',%s)""", (self.lead,))
            rows = cur.fetchall()
        for wid, op, data, bound in rows:
            try:
                req = Request(**data)
            except (TypeError, ValueError):
                logging.warning('Invalid planning grant held')
                continue
            if (req.principal,req.environment,req.lead) != (self.principal,'dev',self.lead):
                continue
            work = UUID(str(wid))
            if self.gate.operation(req,work) == str(op):
                yield req,work,bound

    def binding(self, req):
        matches = [(work, bound) for request,work,bound in self._grants() if req == request]
        if len(matches) != 1:
            raise PermissionError('unbound or revoked planning request')
        return matches[0]

    def recover(self, wait):
        """Called at startup and on a trusted notification, never from agent text."""
        for req,_,_ in self._grants():
            try:
                wait.register(req)
            except (ValueError, PermissionError):
                logging.warning('Planning registration held')

    def execute(self, name, wid, actor, *args):
        if actor != self.lead or name not in ('reserve_review','begin_review','release_unstarted','review_page'):
            raise PermissionError('unsupported review operation')
        with transaction(self._dsn) as cur:
            cur.execute("SELECT work_threads." + name + "('staging',%s,%s," +
                        ','.join(['%s']*len(args)) + ')', (wid,actor,*args))
            return cur.fetchone()[0]

    def page(self, wid, actor, after):
        return self.execute('review_page',wid,actor,after)

    @contextmanager
    def publication(self, wid, actor, operation, text):
        if actor != self.lead:
            raise PermissionError('wrong lead')
        with transaction(self._dsn) as cur:
            cur.execute("SELECT work_threads.allow_publication('staging',%s,%s,%s,%s)",
                        (wid,actor,operation,text))
            yield cur.fetchone()[0] is True
