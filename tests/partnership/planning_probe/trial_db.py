import os, psycopg2
from pathlib import Path
from native_coordination import threads
if not __debug__ or not os.environ.get("PROBE_ROOT"):
    raise RuntimeError("run only with a disposable probe")
home = Path(os.environ["PROBE_ROOT"]).resolve()
if str(home) != os.environ.get("PGHOST") or not (home / "data/PG_VERSION").exists():
    raise RuntimeError("disposable socket required")
with psycopg2.connect("user=owner") as conn:
    with conn.cursor() as cur:
        cur.execute("SHOW data_directory")
        if Path(cur.fetchone()[0]).resolve() != home / "data":
            raise RuntimeError("wrong database")
conn.close()
threads.install("user=owner")
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
threads.grant("user=owner","staging","chief",{"owner":"person","mc":"agent"})
def sql(query,*args,user='owner'):
    with psycopg2.connect('user='+user) as db,db.cursor() as cur:
        cur.execute(query,args or None)
        if cur.description:
            return cur.fetchone()[0]
roles={'mc':'mc_probe','cos':'cos_probe','other':'other_probe'}
for actor,role in roles.items():
    sql('CREATE ROLE '+role+' LOGIN')
    sql('GRANT USAGE ON SCHEMA work_threads TO '+role)
    sql("INSERT INTO work_threads.acts_for(installation,login,participant,kind) VALUES ('staging',%s,%s,'agent')",role,actor)
sql(Path(__file__).with_name('reserve.sql').read_text())
sql('GRANT EXECUTE ON FUNCTION work_threads.reserve_review(text,uuid,text,uuid,bigint,bigint,uuid,bigint) TO mc_probe,cos_probe,other_probe')
sql('GRANT EXECUTE ON FUNCTION work_threads.begin_review(text,uuid,text,uuid) TO mc_probe,cos_probe,other_probe')
t=threads.Threads("user=chief","staging")
def start():
    work=t.open('owner',uuid4(),'chat',str(uuid4()),'test','Compare options','mc')['work']
    t.member(work,'owner',uuid4(),'join','cos')
    return work
def reserve(work,actor,op):
    return sql("SELECT work_threads.reserve_review('staging',%s,%s,%s,100,%s)",work,actor,op,t.read(work,'owner')['work']['head'],user=roles[actor])
def begin(work,actor,op):
    return sql("SELECT work_threads.begin_review('staging',%s,%s,%s)",work,actor,op,user=roles[actor])
def settle(work,op,actual,user='owner'):
    return sql("SELECT work_threads.record_cost('staging',%s,%s,%s)",work,op,actual,user=user)

from contextlib import contextmanager
sql('GRANT EXECUTE ON FUNCTION work_threads.allow_publication(text,uuid,text,uuid,text) TO mc_probe,cos_probe')
@contextmanager
def publication(wid,actor,op,text):
    with psycopg2.connect('user='+roles[actor]) as conn,conn.cursor() as cur:
        cur.execute("SELECT work_threads.allow_publication('staging',%s,%s,%s,%s)",(wid,actor,op,text))
        yield cur.fetchone()[0]

sql('GRANT EXECUTE ON FUNCTION work_threads.review_page(text,uuid,text,bigint) TO mc_probe,cos_probe,other_probe')
def read_work(wid,actor,after):
    return sql("SELECT work_threads.review_page('staging',%s,%s,%s)",wid,actor,after,user=roles[actor])

def confirm_delivery(wid,actor,op,text,state):
    # Only the local test operator holds this connection. Do not grant the
    # ability to certify delivery to either agent.
    with psycopg2.connect('user=owner') as conn,conn.cursor() as cur:
        cur.execute("SELECT state FROM work_threads.work WHERE installation='staging' AND id=%s FOR UPDATE NOWAIT",(wid,))
        if cur.fetchone()!=('open',):
            return False
        cur.execute("""UPDATE work_threads.review_cost c SET delivery=%s
            FROM work_threads.message a WHERE c.installation='staging' AND c.work_id=%s
            AND c.actor=%s AND c.request_id=%s AND c.started AND (c.delivery IS NULL OR c.delivery=%s)
            AND a.installation=c.installation AND a.work_id=c.work_id AND a.command_id=c.request_id
            AND a.author=c.actor AND a.kind='answer' AND a.reply_no=c.ask_no AND a.body=%s
            AND a.no=c.input_no+1 AND a.limited_to IS NULL
            AND EXISTS (SELECT 1 FROM work_threads.member m WHERE m.installation=c.installation
                AND m.work_id=c.work_id AND m.participant=c.actor AND m.from_no=c.joined_no AND m.until_no IS NULL)
            AND (%s='saved' OR EXISTS (SELECT 1 FROM work_threads.pending_delivery_change(
                c.installation,c.work_id,NULL) p WHERE p.request_id=c.request_id))""",
            (state,wid,actor,op,state,text,state))
        return cur.rowcount==1
