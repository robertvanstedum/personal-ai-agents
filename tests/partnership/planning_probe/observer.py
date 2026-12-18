"""Disposable host evidence collector. No participant can write dispositions."""
from core.canonical_json import digest


def observe(gate, wait, req, host, resolve, record):
    if wait.allowed(req) is not True or req.lead != gate.actor:
        return 'unknown'
    wid,_=gate.binding(req)
    operation=gate.operation(req,wid)
    with wait.inbox._db() as db:
        db.execute('BEGIN IMMEDIATE')
        if wait._state(db,req)!='ready':
            return 'unknown'
        row=db.execute("""SELECT c.observed_commit,u.operation,r.result_digest
            FROM planning_claims c JOIN planning_work w USING(id)
            LEFT JOIN planning_unsent u USING(id) LEFT JOIN planning_receipts r USING(id)
            WHERE c.id=? AND w.operation=?""",(req.identity,operation)).fetchone()
        if not row:
            return 'unknown'
        pub=wait.publication_id(req,row[0])
        packet=resolve(pub)
        if not packet or packet.get('id')!='consult:'+pub or not packet.get('text'):
            return 'unknown'
        wait._check_source(req,packet)
        expected=digest(packet)
        saved=host.read(packet)
        current=resolve(pub)
        if (not current or digest(current)!=expected or digest(packet)!=expected
                or wait.allowed(req) is not True or gate.binding(req)[0]!=wid):
            return 'unknown'
        if saved is True and row[1] is None and row[2] in (None,digest([pub,packet['text']])):
            state='saved'
        elif saved is False and row[1]==operation and row[2] is None:
            state='unsent'
        else:
            return 'unknown'
        if not record(str(wid),req.lead,operation,packet['text'],state):
            return 'unknown'
        if state=='unsent':
            db.execute('DELETE FROM planning_unsent WHERE id=? AND operation=?',(req.identity,operation))
        return state
