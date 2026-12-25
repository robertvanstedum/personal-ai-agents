"""Independent probes written by Codex for the Step 6 retest (commit 151690b27), adopted into the regression suite
under decision D-27. They are Codex's, not the builder's; fresh ones are to be written for each retest.
Run only against the disposable local slice 1 stack, exclusively (each probe resets the lab).
From the project folder: make slice1-probes
Each probe resets the lab and saves its case trail and results.json under evidence/codex-probes/.
"""
import json, traceback, sys
from pathlib import Path
from ms import common, infra, ledger, trailpage
from ms.session import Session
out=Path(__file__).resolve().parents[2]/'evidence'/'codex-probes'
out.mkdir(parents=True,exist_ok=True)
results={}
def check(name,actual,expected):
    checks[name]=dict(actual=actual,expected=expected,passed=actual==expected)
def query(sql):
    return s.conn.execute(sql).fetchall()
def data():
    return ledger.build(s.conn)
def messages():
    return [r['body'] for r in data()['provider']]
def send(at,active=True,**kw):
    return s.emit('M-22',[(100,1)] if active else [],at=at,**kw)
def run(fn):
    global s,checks
    checks={}
    key=fn.__name__
    rid=infra.reset_run(key,63,common.at_local('2026-12-18','08:00',common.load_fleet()),profile='realistic',overrides={'max_open_cases':1} if key=='open_case_cap' else None)
    s=Session()
    result=results[key]=dict(run=rid,checks=checks)
    try:
        fn()
        result['ledger']=data()
        result['outbox']=query('select i.purpose, i.status, o.published,o.published_wall is not null as broker_time from outbox o join intents i using(intent_id) order by i.seq')
        trailpage.write(out/(key+'.html'))
    except Exception:
        result['error']=traceback.format_exc()
        print(result['error'])
    finally:
        s.close()
    result['pass']=bool(checks) and 'error' not in result and all(x['passed'] for x in checks.values())
    print(key,result['pass'],{k:v for k,v in checks.items() if not v['passed']},flush=True)
    (out/'results.json').write_text(json.dumps(results,indent=2,default=str)+'\n')

@run
def submission():
    send('08:01')
    send('08:02',False)
    s.hold_sends()
    send('08:03')
    check('prior occurrence cannot authorize',s.acknowledge(41,'Dana')['result'],'refused')
    s.advance(to='08:08')
    check('still escalates',[i['recipient'] for i in data()['intents'] if i['occ']==2],['Dana','Lee'])
    check('alternate in flight',s.acknowledge(41,'Lee')['result'],'refused')
    s.release_sends()
    check('submitted alternate',s.acknowledge(41,'Lee')['result'],'done')

@run
def identity():
    send('08:01')
    def ack(n=41,who='Dana'):
        return s.acknowledge(n,who,command_id='p2')
    check('first',ack()['result'],'done')
    check('actor',ack(who='Lee')['result'],'refused')
    check('target',ack(42)['result'],'refused')
    check('operation',s.assign(41,'Lee','Dana',command_id='p2')['result'],'refused')
    check('exact',ack().get('replayed'),True)
    check('audit',len(query("select * from trail where kind='command_conflict'")),3)
    s.advance(to='08:31')
    def complete(note):
        return s.complete_work_order(1,'Nolan',note,command_id='wo')
    check('complete',complete('verified')['result'],'done')
    check('payload',complete('other')['result'],'refused')
    check('preserved',data()['work_orders'][0]['note'],'verified')

@run
def provider_gap():
    send('08:01')
    p=s.pipe.notifier.provider
    real=p.send
    def gap(*args):
        receipt=real(*args)
        p.send=real
        check('provider has both',len(messages()),2)
        check('step unrecorded',data()['intents'][-1]['status'],'In flight')
        send('08:07',False,dispatch=False)
        return receipt
    p.send=gap
    s.advance(to='08:06')
    s.advance(to='08:25')
    check('one clear each',[x['recipient'] for x in data()['provider'] if 'no longer' in x['body']],['Dana','Lee'])

@run
def pending_return():
    send('08:01')
    send('08:03',False,dispatch=False)
    send('08:11',dispatch=False)
    s.pipe.drain()
    check('one combined',len(messages()),2)
    check('right times','cleared 08:03 and returned 08:11' in messages()[-1],True)
    check('due',[x['due'] for x in data()['timers'] if x['occ']==2 and x['kind'].startswith('step')],['08:16','08:26'])
    check('eligible',s.acknowledge(41,'Dana')['result'],'done')
    s.advance(to='08:14')
    check('old close inert',data()['cases'][0]['status'],'Acknowledged')

@run
def claimed_return():
    send('08:01')
    s.hold_sends()
    send('08:03',False)
    check('clear has not left',len(messages()),1)
    send('08:05')
    s.release_sends()
    check('only combined after first',len(messages()),2)
    check('no stale normal',any('no longer' in x for x in messages()),False)
    check('combined','cleared 08:03 and returned 08:05' in messages()[-1],True)

@run
def latest_clear():
    send('08:01')
    s.acknowledge(41,'Dana')
    send('08:03',False)
    send('08:12:59')
    send('08:14',False)
    s.advance(to='08:23:59')
    check('still normal',data()['cases'][0]['status'],'Returned to normal')
    s.advance(to='08:24')
    c=data()['cases'][0]
    check('automatic',[c['closed'],c['fleeting'],c['occ']],['08:24',True,2])
    check('no review claim',len(query("select * from trail where detail::text ilike '%review%'")),0)

@run
def history():
    send('08:01',event_id='Z-first')
    send('08:02',False,event_id='B-clear')
    send('08:12',event_id='A-return')
    send('08:13',repeat=3,every='7s')
    path=out/'history.html'
    trailpage.write(path)
    old,new=path.read_text().split('<h2>Case 42')
    check('old isolated',['Z-first' in old,'B-clear' in old,'A-return' in old],[True,True,False])
    check('new isolated',['Z-first' in new,'B-clear' in new,'A-return' in new],[False,False,True])
    check('observed repeats','08:13:07–08:13:21' in new,True)
    check('chronological ledger',data()['cases'][0]['events'],dict(count=2,first='Z-first',last='B-clear'))

@run
def evidence():
    send('08:01')
    for bad in ['false',None,0,1,[],{}]:
        check(repr(bad),s.emit_invalid('M-22',set={'complete':bad})['result'],'rejected')
    check('absent',s.emit_invalid('M-22',remove=['complete'])['result'],'rejected')
    send('08:03',False,complete=False)
    check('still active',data()['conditions'][0]['status'],'Confirmed active')
    check('refusals',data()['rejected'],7)
    send('08:04',False)
    check('trusted clear',data()['cases'][0]['cleared'],'08:04')

@run
def relay():
    send('08:01',dispatch=False)
    relay=s.pipe.relay
    real=relay.producer
    ids=[]
    class Fake:
        def produce(self,topic,key,value,on_delivery):
            ids.append(json.loads(value)['intent_id'])
            if len(ids)==2: on_delivery('synthetic broker refusal',None)
        def flush(self,timeout): return 1
    relay.producer=Fake()
    relay.drain()
    check('timeout',query('select published from outbox')[0]['published'],False)
    try: relay.drain()
    except RuntimeError as e: check('error surfaced','synthetic broker refusal' in str(e),True)
    check('failure',query('select published from outbox')[0]['published'],False)
    relay.producer=real
    s.pipe.drain()
    row=query('select intent_id,published from outbox')[0]
    check('same id',ids,[str(row['intent_id'])]*2)
    check('confirmed once',[row['published'],len(messages())],[True,1])

@run
def cancelled_outbox():
    send('08:01',dispatch=False)
    send('08:02',False,dispatch=False)
    check('no dispatch',len(messages()),0)
    check('no false publish',query('select published from outbox')[0]['published'],False)

@run
def summary_survives_clear():
    for i in range(1,9):
        s.emit('L-%04d'%i,[(110,0)],at='08:01')
    check('held',len(messages()),6)
    s.emit('L-0007',[],at='08:02')
    s.advance(to='08:11')
    check('summary for remaining live alarm',len([m for m in messages() if 'more alarm' in m]),1)

@run
def sliding_limit():
    s.emit('M-17',[(110,0)],at='08:01')
    for i in range(1,7):
        s.emit('L-%04d'%i,[(110,0)],at='08:02')
    s.advance(to='08:11')
    s.emit('M-22',[(110,0)],at='08:11:01')
    n=query("select count(*) n from intents where recipient='Dana' and sent_at > (select clock_now - interval '10 minutes' from run)")
    check('all messages including summary within cap',n[0]['n']<=6,True)

@run
def open_case_cap():
    send('08:01')
    s.emit('M-17',[(110,0)],at='08:02')
    check('paging held',len(messages()),1)
    check('limit logged',len(query("select * from trail where kind='platform_alarm'")),1)
    s.advance(to='08:32')
    check('standing still monitored',sorted(x['machine'] for x in data()['work_orders']),['M-17','M-22'])

@run
def chattering():
    for i in range(3):
        send(f'0{8+i}:01' if i<2 else '10:01')
        check('work order at occurrence '+str(i+1),len(data()['work_orders']),int(i==2))
        if i<2: send(f'0{8+i}:02',False)
    s.advance(to='10:31')
    check('standing does not double count',[(x['reason'],x['occurrences']) for x in data()['work_orders']],[('chattering',3)])
    check('planner only',s.complete_work_order(1,'Dana','test')['result'],'refused')
    check('planner',s.complete_work_order(1,'Nolan','replaced')['result'],'done')

@run
def duplicate_restart():
    send('08:01',event_id='repeat-key',commit=False)
    s.restart_evaluator()
    s.pipe.drain()
    s.resend('repeat-key')
    s.acknowledge(41,'Dana')
    s.advance(by='25h')
    s.restart_evaluator()
    s.resend('repeat-key')
    check('one communication after 25h',len(messages()),1)
    check('one case',len(data()['cases']),1)
    check('duplicates',data()['events']['duplicate'],2)
    check('uncommitted replay',data()['events']['replay_skipped'],1)

if any('error' in x for x in results.values()): sys.exit(2)
if not all(x['pass'] for x in results.values()): sys.exit(1)
