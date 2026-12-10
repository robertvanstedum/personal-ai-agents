"""Fixed portal source for recall; no migration, source writes, or fallback store."""
import json
import logging
import os
import stat
import time
import select
import psycopg2
from psycopg2 import extensions
from core.mc_tools.recall import CID, Unavailable
from .conversations import CHAT_SCOPES, conversations_of

_log = logging.getLogger("mc_tools")
# A conversation file keeps documents, turn files, attachments and route turns beside the six fields recall needs, so an
# active chat grows past the 16 KB this read once allowed (#881, staging 9 Dec: one file aborted every recall).
METADATA_MAX = 1024 * 1024
FIELDS = ('id', 'principal', 'legacy', 'archived', 'notes_floor', 'scope', 'created_at')   # all recall reads or compares; created_at never changes

class Excluded(Exception):
    pass


def _like(value):
    """A literal for LIKE/ILIKE: its own %, _ and backslash are matched as themselves."""
    return value.replace('\\','\\\\').replace('%','\\%').replace('_','\\_')

class Source:
    def __init__(self,services,principal):
        self.services,self.principal=services,principal
        self.folder=conversations_of(services).dir
        self.checked={}
        self.skipped={}                       # reason code -> hit conversations whose file recall could not use
        self.seen={}                          # conversation -> its checked metadata, or None (left out)
        self.conn=None
    def begin(self,deadline):self.deadline=deadline
    def check_time(self):
        if time.monotonic()>=self.deadline:raise Unavailable('recall_deadline')
    def wait(self):
        while True:
            self.check_time()
            state=self.conn.poll()
            if state==extensions.POLL_OK:return
            remaining=max(0,self.deadline-time.monotonic())
            if state==extensions.POLL_READ:select.select([self.conn.fileno()],[],[],remaining)
            elif state==extensions.POLL_WRITE:select.select([],[self.conn.fileno()],[],remaining)
            else:raise Unavailable('recall_database_unavailable')
    def run(self,work):
        try:
            self.check_time()
            if self.conn is None:
                self.conn=psycopg2.connect(self.services.floor._database_url(),async_=True)
                self.wait()
            def q(sql,params=()):
                self.check_time()
                with self.conn.cursor() as cur:
                    cur.execute(sql,params);self.wait()
                    return cur.fetchall() if cur.description else []
            return work(q)
        except Exception as exc:
            # A query given up on (deadline, timeout, any error) may still be running on this connection: drop it, so
            # recheck() and later pages start clean (Grok, PR 883).
            self.close();self.conn=None
            if isinstance(exc,Unavailable):raise
            raise Unavailable('recall_database_unavailable') from None
    def close(self):
        if self.conn is not None:
            try:self.conn.close()
            except Exception:pass
    def metadata(self,cid):
        self.check_time()
        try:
            directory=os.open(self.folder,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                fd=os.open(cid+'.json',os.O_RDONLY|os.O_NOFOLLOW,dir_fd=directory)
                try:
                    s=os.fstat(fd)
                    if not stat.S_ISREG(s.st_mode):raise ValueError()
                    if s.st_size>METADATA_MAX:raise Unavailable('recall_file_too_large')
                    chunks,size=[],0
                    while size<=METADATA_MAX:
                        chunk=os.read(fd,min(65536,METADATA_MAX+1-size))
                        if not chunk:break
                        chunks.append(chunk);size+=len(chunk)
                    if size>METADATA_MAX:raise Unavailable('recall_file_too_large')
                    data=json.loads(b''.join(chunks))
                finally:os.close(fd)
            finally:os.close(directory)
        except Unavailable:raise
        except FileNotFoundError:raise Unavailable('recall_conversation_not_found') from None
        except (OSError,ValueError,TypeError,RecursionError):raise Unavailable('recall_file_unreadable') from None   # deep nesting too (Grok)
        if not isinstance(data,dict) or data.get('id')!=cid or not isinstance(data.get('principal'),str):
            raise Unavailable('recall_file_invalid')
        # Only what recall uses: the rest changes as the chat goes on (attachments, route turns) and is not compared.
        data={k:data[k] for k in FIELDS if k in data}
        if data.get('principal')!=self.principal or data.get('legacy') or data.get('archived'):
            raise Excluded()
        if data.get('notes_floor')!=self.services.floor.floor+'/'+cid:
            raise Unavailable('recall_floor_mismatch')
        scope=data.get('scope')
        if scope is not None and not isinstance(scope,str):
            raise Unavailable('recall_file_invalid')
        if scope not in CHAT_SCOPES|{None}:
            raise Excluded()
        return data
    def eligible(self,cid):
        """A hit's conversation, or None when recall must not use it: another owner's, archived, legacy or out of scope
        (quietly), or a file it cannot use (counted in self.skipped and logged, never fatal). Read once per recall."""
        if cid in self.seen:return self.seen[cid]
        try:conv=self.metadata(cid)
        except Excluded:conv=None
        except Unavailable as exc:
            code=str(exc)
            if code=='recall_deadline':raise
            self.skipped[code]=self.skipped.get(code,0)+1
            _log.warning("mc recall: left %s out (%s)", cid, code)
            conv=None
        self.seen[cid]=conv
        return conv
    def required(self,cid):
        try:return self.metadata(cid)
        except Excluded:raise Unavailable('recall_conversation_excluded') from None
    def current(self,cid,request_id):
        conv=self.required(cid)
        if cid in self.checked and self.checked[cid]!=conv:raise Unavailable('recall_source_changed')
        self.checked[cid]=conv
        def work(q):
            q("SELECT set_config('statement_timeout',%s,false)",[str(max(1,int((self.deadline-time.monotonic())*1000)))])
            return q("SELECT id FROM guild.floor_messages WHERE floor=%s AND request_id=%s AND author=%s AND author_kind='owner' AND record_mode='on_record'",[conv['notes_floor'],request_id,self.principal])
        try: rows=self.run(work)
        except Unavailable:raise
        except Exception:raise Unavailable('recall_database_unavailable') from None
        if len(rows)!=1:raise Unavailable('recall_owner_turn_not_found')
        self.current_scope=(cid,request_id)
    def snapshot(self,conv,current,request_id,boundary,max_bytes):
        self.check_time(); cid=conv['id']
        fresh=self.required(cid)
        if fresh!=conv:raise Unavailable('recall_source_changed')
        self.checked[cid]=conv
        floor=self.services.floor
        def work(q):
            remaining=max(1,int((self.deadline-time.monotonic())*1000))
            q("SELECT set_config('statement_timeout',%s,false)",[str(remaining)])
            # Bound current conversation by a fresh server-resolved kept owner request on every page; the request itself is
            # not history, so it is left out (#881: a word match would otherwise return the question being asked).
            rows=q("""WITH cap AS (
                SELECT CASE WHEN %s THEN (SELECT id FROM guild.floor_messages
                  WHERE floor=%s AND request_id=%s AND author=%s AND author_kind='owner'
                  AND record_mode='on_record') ELSE 9223372036854775807 END AS id), scoped AS (
                SELECT guild.floor_messages.id,author,author_kind,text,created_at FROM guild.floor_messages,cap
                WHERE floor=%s AND record_mode='on_record' AND guild.floor_messages.id<cap.id
                  AND guild.floor_messages.id<=coalesce(%s,9223372036854775807)), bounds AS (
                SELECT count(*) AS n,coalesce(sum(octet_length(text)),0) AS size,
                  coalesce(bool_or(author_kind='owner' AND author<>%s),false) AS foreign_owner,
                  coalesce(max(id),0) AS boundary FROM scoped)
                SELECT cap.id,bounds.n,bounds.size,bounds.foreign_owner,bounds.boundary,
                  CASE WHEN bounds.n<=4000 AND bounds.size<=least(1048576,%s) AND NOT bounds.foreign_owner THEN
                   (SELECT json_agg(json_build_object('id',id,'who',author,'author_kind',author_kind,
                         'text',text,'created_at',created_at) ORDER BY id) FROM scoped) ELSE NULL END
                FROM cap,bounds""",[cid==current,conv['notes_floor'],request_id,self.principal,
                       conv['notes_floor'],boundary,self.principal,max_bytes])
            return rows[0]
        try:cap,n,size,foreign,b,rows=self.run(work)
        except Unavailable:raise
        except Exception:raise Unavailable('recall_database_unavailable') from None
        if cap is None:raise Unavailable('recall_owner_turn_not_found')
        if foreign:raise Unavailable('recall_foreign_owner')
        if n>4000 or size>1048576:return None
        if size>max_bytes:return None,int(b)
        rows=rows or []
        if any(r['author_kind'] not in ('owner','agent','platform') or not isinstance(r['text'],str) for r in rows):
            raise Unavailable('recall_rows_invalid')
        return rows,int(b)
    def search(self,words,current,request_id,boundary,offset,limit,anchor=None):
        """Every on-record note in this portal's conversations, without listing the folder (#881; built to hold up as
        notes and conversations grow: an ILIKE per word, which the trigram index of guild_ui/sql/010 serves when it is
        there, and is still correct without it). The current conversation's notes come first, then newest first. Only
        the conversations hits fall in are checked against their files; a conversation with another owner's notes is
        left out whole. The current request and anything after it are never returned.

        Returns (hits, boundary, position, exhausted, foreign): hits each carry 'cursor', the candidate position just
        after them; position is how far candidates were read; exhausted says there are no more."""
        floor=self.services.floor.floor
        cur_floor=floor+'/'+current
        params={'prefix':_like(floor)+'/c-%','cf':cur_floor,'req':request_id,'me':self.principal,'b':boundary,
                'anchor':anchor or max(words,key=len),'lim':max(20,4*int(limit))}
        match=''
        for i,w in enumerate(words):
            params[f'w{i}']='%'+_like(w)+'%';match+=f" AND text ILIKE %(w{i})s"
        hits,position,exhausted,foreign,left_foreign=[],int(offset),False,set(),set()
        def remaining_ms():
            return str(max(1,int((self.deadline-0.3-time.monotonic())*1000)))
        first=True
        while len(hits)<limit:
            # Leave time to recheck and answer; a stop here is said as time_limit with a continuation.
            if time.monotonic()>=self.deadline-0.4:break
            params['off'],params['nc']=position,bool(first and offset)
            def work(q):
                q("SELECT set_config('statement_timeout',%s,false)",[remaining_ms()])
                return q("""WITH cap AS (SELECT id FROM guild.floor_messages WHERE floor=%(cf)s AND request_id=%(req)s
                        AND author=%(me)s AND author_kind='owner' AND record_mode='on_record'),
                    matches AS NOT MATERIALIZED (SELECT id,floor,author,author_kind,created_at,text FROM guild.floor_messages
                        WHERE floor LIKE %(prefix)s AND record_mode='on_record' AND author_kind IN ('owner','agent','platform')
                          AND (floor<>%(cf)s OR id<(SELECT id FROM cap))
                          AND id<=coalesce(%(b)s,9223372036854775807)"""+match+"""),
                    page AS (SELECT id,floor,author,author_kind,created_at,length(text) AS chars,
                            strpos(lower(text),lower(%(anchor)s)) AS at,text FROM matches
                        ORDER BY floor=%(cf)s DESC,created_at DESC,id DESC OFFSET %(off)s LIMIT %(lim)s)
                    SELECT (SELECT id FROM cap),coalesce(%(b)s,(SELECT max(id) FROM guild.floor_messages),0),
                      (SELECT json_agg(json_build_object('id',id,'floor',floor,'who',author,'author_kind',author_kind,
                          'created_at',created_at,'note_characters',chars,'match_offset',greatest(at-1,0),
                          'character_offset',greatest(at-61,0),'text',substr(text,greatest(1,at-60),320))
                          ORDER BY floor=%(cf)s DESC,created_at DESC,id DESC) FROM page),
                      -- A continuation's first page also counts its candidates, in the same statement and time.
                      CASE WHEN %(nc)s THEN (SELECT count(*) FROM matches) END""",params)[0]
            try:
                cap,b,rows,total=self.run(work)
                if cap is None:raise Unavailable('recall_owner_turn_not_found')
                params['b']=boundary=int(b)
                rows=rows or []
                if first and offset and not rows:
                    # Nothing left at a continuation's position: a genuine end only if exactly that many candidates
                    # match; a changed or made-up position is refused, never answered as a finished, empty search.
                    if total!=offset:raise Unavailable('recall_cursor_invalid')
                    exhausted=True;break
                first=False
                floors={r['floor'] for r in rows}-foreign-left_foreign
                if floors:
                    # Another owner's notes anywhere on a hit's floor leave that whole conversation out (as open does).
                    def owners(q):
                        q("SELECT set_config('statement_timeout',%s,false)",[remaining_ms()])
                        return [f for (f,) in q("""SELECT DISTINCT floor FROM guild.floor_messages
                            WHERE floor=ANY(%s) AND record_mode='on_record' AND author_kind='owner' AND author<>%s""",
                            [sorted(floors),self.principal])]
                    foreign|=set(self.run(owners))
                for row in rows:
                    if time.monotonic()>=self.deadline-0.25:break   # time left for recheck(); the rest by continuation
                    cid=row['floor'][len(floor)+1:]
                    conv=self.eligible(cid) if CID.fullmatch(cid) and row['floor']==floor+'/'+cid else None
                    position+=1                     # only once the row is decided, so a stop never skips it
                    if conv is None or conv['notes_floor']!=row['floor']:continue
                    if row['floor'] in foreign:
                        left_foreign.add(row['floor']);continue
                    if cid not in self.checked:self.checked[cid]=conv     # recheck() reads the file again at the end
                    row.pop('floor');hits.append({**row,'conversation_ref':cid,'cursor':position})
                    if len(hits)>=limit:break
                else:
                    if len(rows)<params['lim']:exhausted=True;break
            except Unavailable as exc:
                # Out of time (or the database slow) after some progress: keep what was found and say time_limit.
                if str(exc) in ('recall_deadline','recall_database_unavailable') and position>offset:break
                raise
            except Exception:
                if position>offset:break
                raise Unavailable('recall_database_unavailable') from None
        return hits,boundary if boundary is not None else 0,position,exhausted,len(left_foreign)
    def recheck(self):
        # The final integrity check has its own half second, so hits a search kept at its time limit are still checked
        # and given, not lost to the search's own deadline (Grok, PR 883).
        self.deadline=max(self.deadline,time.monotonic()+0.5)
        self.check_time()
        self.current(*self.current_scope)
        if any(self.required(cid)!=conv for cid,conv in self.checked.items()):raise Unavailable('recall_source_changed')
