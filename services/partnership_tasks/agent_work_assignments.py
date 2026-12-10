"""Pure canonical assignment projections; hashes match each existing authority."""
import hashlib
import json
from .agent_work_sources import AssignmentAnchor
from .agent_work_journal import Unavailable


def assignments(docs,task):
    result=[];tid=task['task_id']
    def active(owner,role):
        rows=[r for r in owner.get('assignments',()) if r.get('role')==role and r.get('to_revision') is None]
        if len(rows)>1:raise Unavailable('assignment_ambiguous')
        if rows and role in ('holder','lead') and rows[0]['seat']!=owner[role]:raise Unavailable('assignment_mismatch')
        return rows[0] if rows else None
    for role in ('holder','verifier','delegate','contributor','duty'):
        # Executor authority requires exactly one active interval for exact seat;
        # multiple contributors are valid only as separate seat anchors.
        seats={r['seat'] for r in task.get('assignments',()) if r.get('role')==role and r.get('to_revision') is None}
        for seat in sorted(seats):
            rows=[r for r in task['assignments'] if r['role']==role and r['seat']==seat and r.get('to_revision') is None]
            if len(rows)!=1:raise Unavailable('assignment_ambiguous')
            row=rows[0]
            if role=='holder' and seat!=task['holder']:raise Unavailable('assignment_mismatch')
            raw=dict(schema='dispatcher-executor-assignment/1',task=tid,environment=task['environment'],data_scope=task['data_scope'],assignment=row)
            ref='sha256:'+hashlib.sha256(json.dumps(raw,sort_keys=True,separators=(',',':')).encode()).hexdigest()
            result.append(AssignmentAnchor('dispatcher-executor-assignment/1','executor',role,seat,tid,ref))
    for role,field in (('author','holder'),('test','verifier'),('review','verifier'),('publisher','lead'),('verifier','lead')):
        owner=task
        if field=='lead' and task.get('parent_ref'):
            owner=docs.get('tasks/'+task['parent_ref']+'.json')
            if owner is None or owner['data_scope']!=task['data_scope'] or owner['environment']!=task['environment']:continue
        row=active(owner,field)
        if row is None:continue
        raw=dict(task=tid,owner_task=owner['task_id'],environment=task['environment'],data_scope=task['data_scope'],role=role,assignment=row)
        ref='sha256:'+hashlib.sha256(json.dumps(raw,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        result.append(AssignmentAnchor('publisher-assignment/1',role,field,row['seat'],owner['task_id'],ref))
    return tuple(result)
