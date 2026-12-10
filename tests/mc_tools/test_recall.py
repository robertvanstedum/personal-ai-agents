import copy
import json
import pytest
from core.mc_tools import recall

C='c-aaaaaaaaaaaa'; D='c-bbbbbbbbbbbb'
def row(i,text):return dict(id=i,text=text,who='owner',author_kind='owner',created_at='2026-10-24T00:00:00Z')
class Source:
    def __init__(self,rows):self.rows=rows;self.checked=0;self.caps=[]
    def begin(self,d):pass
    def current(self,c,r):assert c==C and r=='request'
    def conversations(self):return [dict(id=c) for c in sorted(self.rows)]
    def snapshot(self,c,current,request,boundary,budget):
        cap=min(boundary if boundary is not None else 999,2 if c['id']==current else 999);self.caps.append(cap)
        rows=[r for r in self.rows[c['id']] if r['id']<=cap];b=max((r['id'] for r in rows),default=0)
        return (rows if sum(len(r['text'].encode()) for r in rows)<=budget else None,b)
    def search(self,convs,words,current,request,boundary,offset,limit,anchor=None):
        # The SQL's rules in Python: current request (id 2 in C) and later left out, every word, current first, newest.
        rows=[dict(r,conversation_ref=c['id']) for c in convs for r in self.rows[c['id']] if not (c['id']==current and r['id']>=2)]
        b=boundary if boundary is not None else max((r['id'] for r in rows),default=0)
        rows=[r for r in rows if r['id']<=b and all(w in r['text'].lower() for w in words)]
        rows.sort(key=lambda r:(r['conversation_ref']==current,r['created_at'],r['id']),reverse=True)
        return [dict(r) for r in rows[offset:offset+limit]],b,0
    def recheck(self):self.checked+=1

def read(s,a):return recall.read(s,a,current_conversation=C,request_id='request')
def test_find_pages_by_notes_and_never_returns_the_current_request_or_later():
    s=Source({C:[row(1,'needle one needle two'),row(2,'needle request'),row(3,'needle forbidden')],
              D:[row(4,'needle four'),row(5,'needle five')]})
    args=dict(action='find',query='needle',limit=1);items=[]
    for _ in range(10):
        out=read(s,args);items+=out['items']
        if out['complete']:break
        args['continuation']=out['continuation']
    assert [(r['conversation_ref'],r['id']) for r in items]==[(C,1),(D,5),(D,4)]     # current first, then newest
    assert [r['match_offset'] for r in items]==[0,0,0]
    assert s.checked>=3

def test_open_unicode_pages_and_source_change():
    s=Source({C:[row(1,'🙂"\\'*4000),row(2,'end'),row(3,'secret later')]})
    args=dict(action='open',conversation_ref=C,limit=1);texts=[]
    for _ in range(20):
        out=read(s,args);assert len(recall.packed(out))<=recall.MAX_OUTPUT;texts += [x['text'] for x in out['items']]
        if out['complete']:break
        args['continuation']=out['continuation']
    assert ''.join(texts)==s.rows[C][0]['text']+'end'
    s.rows[C][0]['text']='changed'
    with pytest.raises(recall.Unavailable,match='source_changed'):read(s,args)

def test_forged_cursor_cannot_change_scope_or_expose_the_current_request():
    s=Source({C:[row(1,'needle'),row(2,'needle'),row(3,'later needle')],D:[row(4,'needle')]})
    args=dict(action='find',query='needle',limit=1);out=read(s,args)
    sig,cur=recall.request({**args,'continuation':out['continuation']});cur['b']=999999
    again=read(s,{**args,'continuation':recall.token(cur)})
    assert all(r['conversation_ref']!=C or r['id']<2 for r in again['items'])
    cur['h']='f'*64
    with pytest.raises(recall.Unavailable,match='source_changed'):read(s,{**args,'continuation':recall.token(cur)})
    cur['h']=recall.request({**args,'continuation':out['continuation']})[1]['h'];cur['c']=D
    with pytest.raises(recall.Unavailable,match='cursor_invalid'):read(s,{**args,'continuation':recall.token(cur)})

def test_limits_and_query_binding():
    s=Source({C:[row(1,'literal * /CoS needle needle')]});a=dict(action='find',query='needle',limit=1)
    out=read(s,a)
    with pytest.raises(recall.Unavailable,match='cursor_invalid'):read(s,{**a,'query':'CoS','continuation':out['continuation']})
    with pytest.raises(recall.Unavailable):read(s,dict(action='open',conversation_ref='../private'))
    assert read(s,dict(action='find',query='* /CoS'))['items']

def test_deadline_no_false_empty_answer():
    s=Source({C:[row(1,'needle')]});ticks=iter([0,3])
    with pytest.raises(recall.Unavailable,match='deadline'):
        recall.read(s,dict(action='find',query='needle'),current_conversation=C,request_id='request',clock=lambda:next(ticks))

def test_open_work_budget_continues():
    s=Source({C:[row(1,'a')],D:[row(3,'x'*100),row(4,'y'*100)]})
    from unittest.mock import patch
    with patch.object(recall,'MAX_WORK',150):out=read(s,dict(action='open',conversation_ref=D))
    assert not out['complete'] and out['continuation'] and 'work_limit' in out['partial_because']


def test_every_eligible_conversation_is_searched_in_one_call():
    rows={f'c-{i:012x}':[row(1,'other')] for i in range(400)}
    rows['c-000000000000']=[row(1,'the needle in the oldest')]
    rows[C]=[row(1,'a')]
    s=Source(rows);out=read(s,dict(action='find',query='needle'))
    assert [r['conversation_ref'] for r in out['items']]==['c-000000000000']
    assert out['complete'] and out['conversations_searched']==401 and out['partial_because']==[]
