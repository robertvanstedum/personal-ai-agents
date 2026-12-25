"""Staging probe only. Authenticated bindings come from the host, never the prompt."""
from dataclasses import asdict
from uuid import UUID
from contextlib import nullcontext
from core.lead_wake.planning_wait import BeginUnknown
from core.canonical_json import digest


class WorkHeld(Exception):
    pass


class WorkGate:
    def __init__(self, actor, binding, execute, read_work):
        self.read_work = read_work
        self.actor, self.binding, self.execute = actor, binding, execute

    @staticmethod
    def operation(req,wid):
        return str(UUID(hex=digest(['planning-work',str(wid),asdict(req)]).split(':')[-1][:32]))

    def publish(self,wait,req,host,resolve,lock):
        def publication(request,op,text):
            wid,_=self.binding(request)
            if request.lead!=self.actor or self.operation(request,wid)!=op:
                return nullcontext(False)
            return lock(str(wid),self.actor,op,text)
        return wait.publish_saved(req,host,resolve,publication=publication)

    def snapshot(self,wid):
        # Use the participant's own read privilege and require every page
        # to describe one unchanged, complete work revision.
        after=0
        head=None
        messages=[]
        while True:
            page=self.read_work(str(wid),self.actor,after)
            if page is None:
                return None
            work=page['work']
            if work['id']!=str(wid) or work['state']!='open':
                return None
            if head is None:
                head=work['head']
            if type(head) is not int or head<1 or head!=work['head']:
                return None
            if not page['messages']:
                return None
            for row in page['messages']:
                if row['no']!=after+1 or row['no']>head:
                    return None
                messages.append(row)
                after=row['no']
            if page['next']!=after:
                return None
            if after==head:
                return dict(work=work,messages=messages)

    def review(self, wait, req, runtime, resolve_source, run, *, ask_no=None):
        if req.lead != self.actor or req.environment not in ('dev','synthetic'):
            raise PermissionError('unbound lead')
        if wait.status(req) != 'ready':
            return False
        wid, bound = self.binding(req)
        if not isinstance(wid,UUID) or type(bound) is not int or bound<=0:
            raise PermissionError('unbound work')
        from decimal import Decimal
        if Decimal(str(runtime.review_bound))*1_000_000 > bound:
            raise PermissionError('understated bound')
        snapshot=self.snapshot(wid)
        if not snapshot:
            return False
        op=self.operation(req,wid)
        ticket=str(UUID(hex=digest(['review-ticket',op,snapshot['work']['head']]).split(':')[-1][:32]))
        args=(str(wid),self.actor,ticket)
        def reserve_work():
            # Only the durable local claimant can retry a lost reservation ACK.
            if self.execute('reserve_review',*args,bound,snapshot['work']['head'],op,ask_no) not in ('reserved','pending'):
                raise WorkHeld()
            return lambda: self.execute('release_unstarted',*args)
        def dispatch(request,sha,admission):
            admission.check()
            if self.binding(request)!=(wid,bound) or wait.status(req)!='completion_unknown':
                raise PermissionError('work changed')
            try:
                result=self.execute('begin_review',*args)
            except Exception as exc:
                raise BeginUnknown('work start unconfirmed') from exc
            if type(result) is not bool:
                raise BeginUnknown('work start response missing')
            return result
        def deliver(request,sha,held):
            return run(request,sha,held,snapshot)
        try:
            return wait.start_review(req,runtime,resolve_source,deliver,begin_work=dispatch,reserve_work=reserve_work,work_op=op,ticket=ticket)
        except WorkHeld:
            return False
