"""Exact-result review consumer. Explicit construction only; no import-time worker.

Read and commit credentials are distinct. The task service atomically commits
review+publication. Once committed, delivery belongs to the publication outbox,
not to current wake eligibility. Unknown inference never gets another attempt.
"""
import json
import math
import uuid
from core.canonical_json import digest
from core.lead_wake.inbox import StaleWake, Conflict
from services.partnership_tasks.client import command
from services.helper_seats.spend import CapReached


class Runtime:
    def __init__(self, *, inbox, reader, committer, principal, lead, environment,
                 host, reviewer, charters, ledger_for, review_bound, review_reserve):
        if lead not in ('mc', 'cos') or not principal or not environment:
            raise ValueError('host identity required')
        if not all(math.isfinite(v) for v in (review_bound,review_reserve)) or review_bound <= 0 or review_reserve < review_bound:
            raise ValueError('review budget bound required')
        self.inbox, self.reader, self.committer = inbox, reader, committer
        self.principal, self.lead, self.environment = principal, lead, environment
        self.host, self.reviewer, self.charters = host, reviewer, charters
        self.ledger_for, self.review_bound, self.review_reserve = ledger_for, review_bound, review_reserve
        from core.lead_wake.inline import Inline
        self.inline = Inline(inbox)
        with inbox._db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS return_commands(operation_id TEXT PRIMARY KEY, command TEXT NOT NULL)')
            # Older builds suppressed these without proving delivery. Reconcile
            # them through existing acceptance, never a fresh inference.
            db.execute("UPDATE entries SET state='queued' WHERE state='reviewed_elsewhere'")

    def publication(self, op):
        row = self.reader.get('outbox', 'OB-publish-'+op[8:])
        if row is None:
            return None
        p = row['packet']
        if (row['operation'] != 'publish_return' or row['destination'] != 'lead_publication'
                or row['bundle_digest'] != digest(p) or p['wake_operation_id'] != op
                or p['principal'] != self.principal or p['lead'] != self.lead
                or p['environment'] != self.environment):
            raise Conflict('publication differs')
        expected = self.inbox.review(op)
        if expected is None:
            with self.inbox._db() as db:
                saved = db.execute('SELECT command FROM return_commands WHERE operation_id=?',(op,)).fetchone()
            payload = json.loads(saved[0])['payload'] if saved else {}
            expected = {k:payload[k] for k in ('verdict','reasons','answer')} if payload.get('existing_review_id') else None
            if payload.get('existing_review_id') != p['review_id']:
                raise Conflict('accepted review differs')
        if expected != p['review']:
            raise Conflict('publication review differs')
        return row

    def context(self, packet):
        task = self.reader.get('task', packet['task_id'])
        source = self.reader.get('source_event', packet['source_event_id'])
        if not task or not source or not task['artifact_sets']:
            raise StaleWake('missing evidence')
        current = task['artifact_sets'][-1]
        if current['digest'] != packet['result_digest'] or source['source'] != packet['source_ref']:
            raise StaleWake('changed evidence')
        found = self.charters.chartered(packet['charter_ref'])
        if found is None:
            raise StaleWake('charter unavailable')
        charter, kind = found
        if self.lead not in charter.leads or packet['data_scope'] not in charter.scopes:
            raise StaleWake('charter scope changed')
        # Verify the same edition and limitations on an automatic return as on a live read.
        import os
        if (os.getenv("MINIMOI_ENV") == "staging" and os.getenv("MINIMOI_ROLE") == "standby"
                and os.getenv("BASE_URL") == "https://dev.minimoi.ai"):
            from core.partner_work.helper_check import inspect_return
            if (task.get("task_id") != packet["task_id"] or task.get("charter_ref") != packet["charter_ref"]
                    or source.get("source_event_id") != packet["source_event_id"]
                    or source.get("environment") != self.environment
                    or source.get("data_scope") != packet["data_scope"]):
                raise StaleWake('return binding changed')
            checked = inspect_return(self.reader, task, lead=self.lead, helper=charter.seat,
                                     environment=self.environment, scope=packet["data_scope"])
            if checked["status"] != "result":
                raise ValueError('helper result could not be verified')
            return task, charter, kind, dict(request=source["content"], results=[checked["result"]],
                                             drafted_by=charter.seat, evidence_check=checked["evidence_check"],
                                             resume=checked["resume"])
        artifacts = []
        for ref in current['artifacts']:
            if ref['store'] != 'task_service':
                raise ValueError('unsupported helper evidence')
            row = self.reader.get('source_event', ref['id'])
            if (row is None or row['data_scope'] != packet['data_scope']
                    or row['source']['store'] != 'helper-result'
                    or row['provenance']['actor_seat'] != charter.seat
                    or digest(row['content']) != ref['digest']):
                raise ValueError('unverified helper evidence')
            artifacts.append(row['content'])
        return task, charter, kind, {'request': source['content'], 'results': artifacts,
                                    'drafted_by': charter.seat}

    def reserve(self, op, task, charter, kind):
        ledger = self.ledger_for(charter)
        cap = kind['per_task_budget_usd']
        ledger.allocate_task(task['task_id'], task_cap=cap, review_reserve=self.review_reserve)
        reservation=ledger.reserve('review-'+op, bound_usd=self.review_bound, task_spent=0,
                       task_cap=cap, purpose='lead-review', task_id=task['task_id'], part='review')
        # Conservative bound remains charged until independently verified usage;
        # provider prose and token guesses never release spend.
        # Only the invoking frame may prove it never entered the reviewer.
        return lambda: ledger.settle(reservation,0)

    def commit(self, op, packet, result, existing_review_id=None):
        with self.inbox._db() as db:
            row = db.execute('SELECT command FROM return_commands WHERE operation_id=?',(op,)).fetchone()
        if row:
            cmd = json.loads(row[0])
        else:
            task = self.reader.get('task',packet['task_id'])
            cmd = command('task.commit_helper_return','task',packet['task_id'],
                dict(wake_operation_id=op,result_digest=packet['result_digest'],**result,
                     **({'existing_review_id':existing_review_id} if existing_review_id else {})),
                command_id='cmd-return-'+op[8:],environment=self.environment,
                scope=packet['data_scope'],expected_revision=task['revision'])
            raw = json.dumps(cmd,sort_keys=True)
            with self.inbox._db() as db:
                db.execute('INSERT OR IGNORE INTO return_commands VALUES(?,?)',(op,raw))
                kept = db.execute('SELECT command FROM return_commands WHERE operation_id=?',(op,)).fetchone()[0]
            if kept != raw:
                raise Conflict('commit command changed')
        result = self.committer.submit(cmd)  # client reconciles lost ACK by exact command
        if result['outcome'] != 'accepted':
            with self.inbox._db() as db:
                db.execute("UPDATE entries SET state='commit_blocked' WHERE operation_id=? AND state IN ('reviewed','queued')",(op,))
                db.execute("UPDATE reviews SET failure='commit_refused' WHERE operation_id=?",(op,))
            return False
        return self.publication(op) is not None

    def pass_once(self):
        report=[]
        for op, packet in self.inbox.pending():
            try:
                # A committed result survives Stop. Never ask current wake
                # authority before reconciling this immutable intent.
                if self.inline.reconcile(op, self.host):
                    report.append((op,'presented_inline'))
                    continue
                if self.publication(op):
                    report.append((op,'committed'))
                    continue
                if self.inbox.resolve(op) != packet:
                    raise StaleWake('wake changed')
                with self.host.lane(op,packet) as admitted:
                    if not admitted:
                        report.append((op,'busy'))
                        continue
                    if self.publication(op):
                        report.append((op,'committed'))
                        continue
                    result = self.inbox.review(op)
                    if result is None:
                        task,charter,kind,context = self.context(packet)
                        if task['state']=='completed' or any(r['reviewer']==self.lead and r['reviewed_set_digest']==packet['result_digest'] for r in task['reviews']):
                            from services.helper_seats.presentation import accepted_result
                            from services.partnership_tasks.helper_return import displayed_text
                            try:
                                approved, rid = accepted_result(task, self.lead, self.reader.get)
                            except ValueError:
                                # Changes requested is not approved content to publish.
                                with self.inbox._db() as db:
                                    db.execute("UPDATE entries SET state='reviewed_elsewhere' WHERE operation_id=? AND state='queued'",(op,))
                                report.append((op,'reviewed_elsewhere'))
                                continue
                            text = displayed_text(self.lead, task['holder'], approved['answer'])
                            proved = False
                            for candidate in self.inline.candidates(packet, self.principal, rid, text):
                                # A review in another conversation cannot settle this destination.
                                if candidate['source_ref']['id'].split(':')[0] != packet['source_ref']['id'].split(':')[0]:
                                    continue
                                saved = self.host.inline_answer(candidate)
                                if saved and text in saved[1]:
                                    admitted.check()
                                    if self.inbox.resolve(op) != packet:
                                        raise StaleWake('wake changed')
                                    receipt = dict(store=candidate['source_ref']['store'], id=saved[0], result_digest=packet['result_digest'])
                                    self.inline.proved(op, candidate, receipt, digest(saved[1]))
                                    proved = True
                                    break
                            if proved:
                                report.append((op,'presented_inline'))
                            else:
                                # No canonical proof: deliver the already accepted exact evidence,
                                # never ask another model or claim the earlier answer contained it.
                                admitted.check()
                                if self.inbox.resolve(op) != packet:
                                    raise StaleWake('wake changed')
                                report.append((op,'committed' if self.commit(op,packet,approved,rid) else 'commit_refused'))
                            continue
                        claim=uuid.uuid4().hex
                        if not self.inbox.claim(op,claim):
                            continue
                        try:
                            try:
                                release_unsent=self.reserve(op,task,charter,kind)
                            except CapReached:
                                self.inbox.budget_blocked(op,claim)
                                report.append((op,'budget_blocked'))
                                continue
                            try:
                                if self.inbox.resolve(op) != packet:
                                    raise StaleWake('wake changed')
                                try:
                                    admitted.check()
                                except PermissionError as exc:
                                    raise StaleWake('access lost before review') from exc
                            except Exception:
                                release_unsent()
                                raise
                            result=self.reviewer(packet,context)
                            self.inbox.save_review(op,claim,result)
                        except StaleWake:
                            raise
                        except Exception:
                            self.inbox.uncertain(op,claim)
                            report.append((op,'uncertain'))
                            continue
                    admitted.check()
                    if self.inbox.resolve(op) != packet:
                        raise StaleWake('wake changed')
                    report.append((op,'committed' if self.commit(op,packet,result) else 'commit_refused'))
            except StaleWake:
                self.inbox.supersede(op)
                report.append((op,'superseded'))
            except Exception:
                report.append((op,'unavailable'))
        return report
