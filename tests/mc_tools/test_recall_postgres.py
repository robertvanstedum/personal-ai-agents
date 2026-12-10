"""Synthetic disposable PostgreSQL, explicit privacy negatives; no owner data."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from test_tool_path_postgres import Base,DSN,MIGRATIONS,NOTE,OWNER,session_key
from test_board_postgres import BOARD_MIGRATIONS
from minimoi_portal.guild_ui.stores import FloorStores
from minimoi_portal.guild_ui.mc_recall import Source
from core.mc_tools import recall,binding
C='c-aaaaaaaaaaaa';D='c-bbbbbbbbbbbb';NOTE='recall-request'

@unittest.skipUnless(DSN,'disposable PostgreSQL only')
class RecallTests(Base,unittest.TestCase):
    migrations=BOARD_MIGRATIONS+MIGRATIONS
    def install_policy(self,revision='recall-test',change=None):
        def extend(doc):
            doc['rules']=[r for r in doc['rules'] if r['handler']!='recall_v1']
            doc['rules'].append(dict(capability='mc.records.read',version=1,actors=['mc'],origins=['owner_turn'],tier=1,approval='none',source_requirement='current_owner_turn',handler='recall_v1',verify=None,undo=None,egress='none',max_operations_per_turn=20))
            if change:change(doc)
        return super().install_policy(revision,extend)
    def setUp(self):
        super().setUp()
        self.folder=Path(self.tmp.name)/'conversations';self.folder.mkdir()
        self.services=SimpleNamespace(store=SimpleNamespace(folder=self.tmp.name,path='synthetic'),floor=FloorStores(lambda:DSN,floor='guild'))
        self.service.recall_source=lambda:Source(self.services,OWNER)
        self.ledger_id=self.claim(NOTE,C);self.bind(self.ledger_id,NOTE,C);self.run=self.runs[self.ledger_id]
        with self.connect() as conn,conn.cursor() as q:
            q.execute('TRUNCATE guild.floor_messages CASCADE')
            # Disposable negative fixture deliberately permits private rows and large notes. The schema's own
            # checks go back after each test: later tests on this database rely on them (owner note, artifacts).
            q.execute("""SELECT conname,pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='guild.floor_messages'::regclass
                AND conname IN ('floor_messages_record_mode_check','floor_messages_text_check')""")
            self.addCleanup(self.restore_checks,q.fetchall())
            q.execute('ALTER TABLE guild.floor_messages DROP CONSTRAINT IF EXISTS floor_messages_record_mode_check')
            q.execute('ALTER TABLE guild.floor_messages DROP CONSTRAINT IF EXISTS floor_messages_text_check')
        self.meta(C);self.meta(D)
        self.add(C,'old','needle old');self.add(C,NOTE,'current owner request');self.add(C,'later','needle forbidden')
        self.add(D,'prior','needle historical');self.add(D,'private','needle private',mode='off_record')
        self.add('cos','cross-role','needle CoS')
    def restore_checks(self,dropped):
        with self.connect() as conn,conn.cursor() as q:
            q.execute('TRUNCATE guild.floor_messages CASCADE')
            for name,definition in dropped:
                q.execute(f'ALTER TABLE guild.floor_messages ADD CONSTRAINT {name} {definition}')
    def meta(self,c,**extra):
        data=dict(id=c,principal=OWNER,legacy=False,archived=False,scope='operate',notes_floor='guild/'+c);data.update(extra)
        (self.folder/(c+'.json')).write_text(json.dumps(data))
    def add(self,c,key,text,who=OWNER,mode='on_record'):
        return self.one("INSERT INTO guild.floor_messages(floor,request_id,author,author_kind,author_label,text,record_mode,created_at) VALUES(%s,%s,%s,'owner','Owner',%s,%s,now()) RETURNING id",('guild/'+c,key,who,text,mode))[0]
    def invoke(self,args,offered=True):
        return self.call('minimoi_recall',args,key=session_key(C),offered_tools=['minimoi_recall'] if offered else None)
    def test_find_open_private_and_current_boundary(self):
        out=self.invoke(dict(action='find',query='needle'));self.assertEqual(out['status'],'done',out)
        texts=' '.join(r['text'] for r in out['data']['items'])
        self.assertIn('historical',texts);self.assertIn('old',texts)
        for forbidden in ('forbidden','private','CoS'):self.assertNotIn(forbidden,texts)
        out=self.invoke(dict(action='open',conversation_ref=C));self.assertEqual(out['status'],'done',out)
        self.assertNotIn('forbidden',json.dumps(out))
        self.assertNotIn('current owner request',json.dumps(out))       # the question being asked is not history (#881)
        self.assertTrue(self.one('SELECT untrusted_read FROM guild.mc_tool_turns WHERE ledger_id=%s',(self.ledger_id,))[0])
        self.assertEqual(self.one('SELECT count(*) FROM guild.mc_tool_conversation_taint WHERE conversation_id=%s',(C,))[0],1)
    def test_foreign_contamination_fails_closed(self):
        self.add(D,'foreign','private other owner',who='other')
        self.assertEqual(self.invoke(dict(action='open',conversation_ref=D))['status'],'refused')
    def test_archived_foreign_and_bad_floor_not_disclosed(self):
        for extra in (dict(archived=True),dict(principal='other'),dict(notes_floor='cos')):
            self.meta(D,**extra)
            out=self.invoke(dict(action='open',conversation_ref=D));self.assertEqual(out['status'],'refused',out)
            self.assertNotIn('historical',json.dumps(out))
    def test_missing_offer_and_stopped_never_construct_source(self):
        with patch.object(self.service,'recall_source') as source:
            self.assertEqual(self.invoke(dict(action='find',query='needle'),offered=False)['status'],'refused');source.assert_not_called()
            self.finish_turn(self.ledger_id)
            self.assertEqual(self.invoke(dict(action='find',query='needle'))['status'],'refused');source.assert_not_called()
    def test_private_current_request_refused(self):
        with self.connect() as conn,conn.cursor() as q:q.execute("UPDATE guild.floor_messages SET record_mode='off_record' WHERE request_id=%s",(NOTE,))
        self.assertEqual(self.invoke(dict(action='find',query='needle'))['status'],'refused')
    def test_oversized_partial_and_open_refusal(self):
        self.add(D,'large','x'*1048577)
        # find searches every note in one query (#881), the large one too, and sends only excerpts; open still refuses.
        self.add(D,'large-hit','y'*500000+' needle deep '+'z'*500000)
        out=self.invoke(dict(action='find',query='needle deep'));self.assertEqual(out['status'],'done',out)
        self.assertTrue(out['data']['complete'],out);self.assertEqual(out['data']['skipped_oversized'],0)
        [hit]=out['data']['items'];self.assertEqual(hit['match_offset'],500001);self.assertLessEqual(len(hit['text']),320)
        self.assertEqual(hit['note_characters'],1000013);self.assertIn('needle deep',hit['text'])
        self.assertEqual(self.invoke(dict(action='open',conversation_ref=D))['code'],'recall_snapshot_too_large')
    def test_one_query_finds_the_oldest_of_three_hundred_conversations(self):
        # The owner's decision, 9 Dec (#881): every eligible conversation in one search, no conversation cap.
        with self.connect() as conn,conn.cursor() as q:
            for i in range(320):
                cid=f'c-{0xb00000000000+i:012x}';self.meta(cid)
                q.execute("INSERT INTO guild.floor_messages(floor,request_id,author,author_kind,author_label,text,record_mode,created_at)"
                          " VALUES(%s,%s,%s,'owner','Owner',%s,'on_record',now())",('guild/'+cid,'n'+str(i),OWNER,'ordinary talk'))
        old='c-0123456789ab';self.meta(old)
        self.one("INSERT INTO guild.floor_messages(floor,request_id,author,author_kind,author_label,text,record_mode,created_at)"
                 " VALUES(%s,'oldest',%s,'owner','Owner','We should BUILD the Fix for pr #872 tonight','on_record',now()-interval '90 days') RETURNING id",
                 ('guild/'+old,OWNER))
        out=self.invoke(dict(action='find',query='Find our earlier conversation about the PR 872 fix build'))
        self.assertEqual(out['status'],'done',out);d=out['data']
        self.assertEqual([i['conversation_ref'] for i in d['items']],[old])
        self.assertTrue(d['complete'],d);self.assertFalse(d['hits_more']);self.assertEqual(d['partial_because'],[])
        self.assertEqual(d['searched'],'every eligible conversation (no conversation limit)')
    def test_archived_legacy_out_of_scope_and_other_principals_hits_are_dropped_after_the_file_check(self):
        for cid,extra in (('c-a0000000000a',dict(archived=True)),('c-a0000000000b',dict(legacy=True)),
                          ('c-a0000000000c',dict(scope='other-domain')),('c-a0000000000d',dict(principal='someone-else'))):
            self.meta(cid,**extra);self.add(cid,'x','zebra hidden '+cid)
        self.meta('c-a0000000000e');self.add('c-a0000000000e','x','zebra shown')
        out=self.invoke(dict(action='find',query='zebra'));self.assertEqual(out['status'],'done',out);d=out['data']
        self.assertEqual([i['text'] for i in d['items']],['zebra shown'])
        self.assertTrue(d['complete'],d);self.assertNotIn('hidden',json.dumps(d))
        self.assertNotIn('skipped_unreadable',d)                       # left out by rule, quietly, not as a fault
    def test_the_search_index_migration_applies_twice_and_search_stays_correct(self):
        sql=(Path(__file__).resolve().parents[2]/'minimoi_portal/guild_ui/sql/010_floor_messages_search.sql').read_text()
        # As psql runs it: one statement at a time, outside a transaction (CREATE INDEX CONCURRENTLY needs that), twice.
        statements=[x.strip() for x in '\n'.join(l for l in sql.splitlines() if not l.startswith('--')).split(';') if x.strip()]
        self.assertEqual(len(statements),3)
        conn=self.connect();conn.autocommit=True
        try:
            with conn.cursor() as q:
                for _ in range(2):
                    for statement in statements:q.execute(statement)
                q.execute("""SELECT c.relname,i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
                    JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=t.relnamespace
                    WHERE n.nspname='guild' AND t.relname='floor_messages'""")
                valid=dict(q.fetchall())
        finally:conn.close()
        self.assertEqual({k:valid.get(k) for k in ('floor_messages_text_trgm','floor_messages_created')},
                         {'floor_messages_text_trgm':True,'floor_messages_created':True})
        out=self.invoke(dict(action='find',query='HISTORICAL needle'));self.assertEqual(out['status'],'done',out)
        self.assertEqual([i['conversation_ref'] for i in out['data']['items']],[D])
    def test_a_find_continued_to_the_end_gives_every_hit_once_and_a_made_up_one_is_refused(self):
        for k in range(9):
            cid=f'c-c0000000000{k}';self.meta(cid);self.add(cid,'x','walrus '+str(k));self.add(cid,'y','walrus again '+str(k))
        self.meta('c-c0000000000f',archived=True);self.add('c-c0000000000f','x','walrus archived')
        args=dict(action='find',query='walrus',limit=2);seen=[];pages=0
        while True:
            out=self.invoke(args);self.assertEqual(out['status'],'done',out);d=out['data'];pages+=1
            seen+=[(i['conversation_ref'],i['id']) for i in d['items']]
            if d['complete']:break
            self.assertEqual(d['partial_because'],['item_limit']);args['continuation']=d['continuation']
        self.assertEqual(len(seen),18);self.assertEqual(len(set(seen)),18);self.assertEqual(pages,9)
        _,cur=recall.request(dict(action='find',query='walrus',limit=2,continuation=out['data']['continuation'] or
                                  self.invoke(dict(action='find',query='walrus',limit=2))['data']['continuation']))
        cur['n']=10**6
        bad=self.invoke(dict(action='find',query='walrus',limit=2,continuation=recall.token(cur)))
        self.assertEqual(bad['code'],'recall_cursor_invalid')
        # A time-limit continuation can point exactly at the end (19 candidates: 18 hits and the archived one): that is
        # a finished search, not a made-up position (Grok, PR 883).
        cur['n']=19
        end=self.invoke(dict(action='find',query='walrus',limit=2,continuation=recall.token(cur)))
        self.assertEqual(end['status'],'done',end);self.assertTrue(end['data']['complete']);self.assertEqual(end['data']['items'],[])
        cur['n']=20
        self.assertEqual(self.invoke(dict(action='find',query='walrus',limit=2,continuation=recall.token(cur)))['code'],'recall_cursor_invalid')
    def test_open_of_a_conversation_without_a_file_is_not_found(self):
        self.assertEqual(self.invoke(dict(action='open',conversation_ref='c-0000000000aa'))['code'],'recall_conversation_not_found')
    def test_current_conversation_first_newest_next_request_and_others_owner_left_out(self):
        self.add(D,'newer','needle newest in D')
        self.add(C,'reply-after','needle after the request')            # after the current request: never returned
        E='c-eeeeeeeeeeee';self.meta(E);self.add(E,'theirs','needle theirs',who='someone-else')
        (self.folder/'c-dddddddddddd.json').write_text('{bad');self.add('c-dddddddddddd','bad-file','needle in a bad file')
        out=self.invoke(dict(action='find',query='NEEDLE'));self.assertEqual(out['status'],'done',out);d=out['data']
        refs=[i['conversation_ref'] for i in d['items']]
        self.assertEqual(refs[0],C);self.assertNotIn(E,refs)
        self.assertEqual([i['text'] for i in d['items'] if i['conversation_ref']==D][0],'needle newest in D')
        texts=json.dumps(d)
        for absent in ('current owner request','needle after the request','needle forbidden','needle private','needle theirs',
                       'needle in a bad file'):
            self.assertNotIn(absent,texts)
        self.assertEqual(d['skipped_foreign_owner'],1);self.assertEqual(d['skipped_unreadable'],{'recall_file_unreadable':1})
        self.assertEqual(set(d['partial_because']),{'skipped_foreign_owner','skipped_unreadable'})
    def test_metadata_corruption_and_symlink_are_left_out_and_said_never_empty_success(self):
        # #881: one bad file no longer refuses every recall; it is left out, counted, and the answer is incomplete.
        f=self.folder/(D+'.json');f.write_text('{bad')
        for _ in range(2):
            out=self.invoke(dict(action='find',query='needle'));self.assertEqual(out['status'],'done',out)
            self.assertFalse(out['data']['complete']);self.assertEqual(out['data']['skipped_unreadable'],{'recall_file_unreadable':1})
            self.assertNotIn('historical',json.dumps(out))
            self.assertIn('needle old',[i['text'] for i in out['data']['items']])      # the others are still recalled
            self.assertEqual(self.invoke(dict(action='open',conversation_ref=D))['code'],'recall_file_unreadable')
            f.unlink();f.symlink_to(self.folder/(C+'.json'))
    def test_stop_during_source_read_discards_content(self):
        real=self.service.recall_source
        def factory():
            src=real();original=src.recheck
            def stopped():original();self.finish_turn(self.ledger_id)
            src.recheck=stopped;return src
        self.service.recall_source=factory
        out=self.invoke(dict(action='find',query='needle'));self.assertEqual(out['status'],'refused');self.assertNotIn('historical',json.dumps(out))
    def test_continuation_rechecks_current_cap_and_changed_snapshot(self):
        args=dict(action='open',conversation_ref=C,limit=1)
        # Two notes before the current request (which recall leaves out since #881), so one page cannot hold them.
        with self.connect() as conn,conn.cursor() as q:
            q.execute("""INSERT INTO guild.floor_messages(id,floor,request_id,author,author_kind,author_label,text,record_mode,created_at)
                SELECT min(id)-1,%s,'older',%s,'owner','Owner','older note','on_record',now() FROM guild.floor_messages WHERE floor=%s""",
                ('guild/'+C,OWNER,'guild/'+C))
        out=self.invoke(args);self.assertEqual(out['status'],'done',out)
        cursor=out['data']['continuation'];self.assertTrue(cursor)
        _,value=recall.request({**args,'continuation':cursor});value['b']=999999
        out=self.invoke({**args,'continuation':recall.token(value)})
        self.assertEqual(out['status'],'done',out);self.assertNotIn('forbidden',json.dumps(out))
        with self.connect() as conn,conn.cursor() as q:q.execute("UPDATE guild.floor_messages SET text='changed' WHERE floor=%s AND request_id='old'",('guild/'+C,))
        self.assertEqual(self.invoke({**args,'continuation':cursor})['code'],'recall_source_changed')
    def test_wrong_identity_and_old_instance_never_construct_source(self):
        with patch.object(self.service,'recall_source') as source:
            for kwargs in ({'key':session_key('c-cccccccccccc')},{'instance':'b'*32},{'run':'chatcmpl_00000000-0000-0000-0000-000000000000'}):
                out=self.call('minimoi_recall',dict(action='find',query='needle'),offered_tools=['minimoi_recall'],**kwargs)
                self.assertEqual(out['status'],'refused',out)
            source.assert_not_called()

    def test_policy_swap_during_source_read_discards_content(self):
        real=self.service.recall_source
        def factory():
            src=real();original=src.recheck
            def changed():original();self.install_policy('recall-new-policy')
            src.recheck=changed;return src
        self.service.recall_source=factory
        out=self.invoke(dict(action='find',query='needle'));self.assertEqual(out['status'],'refused');self.assertNotIn('historical',json.dumps(out))

    def test_unknown_scope_is_excluded_without_poisoning_known_history(self):
        self.meta(D,scope='outside-mc')
        out=self.invoke(dict(action='find',query='needle'))
        self.assertEqual(out['status'],'done',out)
        self.assertIn('other_scopes',out['data']['excluded'])
        self.assertIn('needle old',json.dumps(out))
        self.assertNotIn('needle historical',json.dumps(out))
        self.assertNotIn(D,json.dumps(out))
        self.assertEqual(self.invoke(dict(action='open',conversation_ref=D))['status'],'refused')
        self.meta(C,scope='outside-mc')
        self.assertEqual(self.invoke(dict(action='find',query='needle'))['status'],'refused')
