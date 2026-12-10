import json
import time
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from minimoi_portal.guild_ui.mc_recall import Source
from core.mc_tools.recall import Unavailable

C='c-aaaaaaaaaaaa'
def fixture(tmp_path):
    folder=tmp_path/'conversations';folder.mkdir()
    data=dict(id=C,principal='robert',legacy=False,archived=False,scope='operate',notes_floor='guild/'+C)
    (folder/(C+'.json')).write_text(json.dumps(data))
    services=SimpleNamespace(store=SimpleNamespace(folder=str(tmp_path),path='synthetic'),floor=SimpleNamespace(floor='guild',_database_url=lambda:'synthetic'))
    s=Source(services,'robert');s.begin(time.monotonic()+2);return s,folder

def test_no_migration_or_source_writes_and_no_folder_listing(tmp_path):
    # #881: recall checks only the conversations its hits fall in; however many files the folder holds, none is listed.
    s,folder=fixture(tmp_path);before={p.name:p.read_bytes() for p in folder.iterdir()}
    assert s.eligible(C)['id']==C
    assert before=={p.name:p.read_bytes() for p in folder.iterdir()}
    from minimoi_portal.guild_ui import mc_recall
    assert not hasattr(mc_recall.Source,'conversations') and not hasattr(mc_recall,'DIRECTORY_MAX')
    for i in range(6000):(folder/str(i)).touch()
    with patch('minimoi_portal.guild_ui.mc_recall.os.scandir') as scan:
        assert s.eligible(C)['id']==C
        scan.assert_not_called()

def test_nonblocking_database_wait_obeys_remaining_deadline(tmp_path):
    from psycopg2 import extensions
    s,_=fixture(tmp_path);s.conn=SimpleNamespace(poll=lambda:extensions.POLL_READ,fileno=lambda:42)
    with patch('minimoi_portal.guild_ui.mc_recall.time.monotonic',side_effect=[0,0,3]),patch('minimoi_portal.guild_ui.mc_recall.select.select') as wait:
        s.deadline=2
        with pytest.raises(Unavailable,match='deadline'):s.wait()
        wait.assert_called_once_with([42],[],[],2)

def test_no_connection_after_deadline(tmp_path):
    s,_=fixture(tmp_path);s.deadline=0
    with patch('minimoi_portal.guild_ui.mc_recall.psycopg2.connect') as connect:
        with pytest.raises(Unavailable):s.run(lambda q:q('SELECT 1'))
        connect.assert_not_called()


def test_unknown_string_scope_excluded_but_bad_floor_and_schema_refused(tmp_path):
    from minimoi_portal.guild_ui.mc_recall import Excluded
    s,folder=fixture(tmp_path);path=folder/(C+'.json');original=json.loads(path.read_text())
    path.write_text(json.dumps({**original,'scope':'other-domain'}))
    assert s.eligible(C) is None and s.skipped=={}                 # out of scope: left out quietly
    with pytest.raises(Unavailable):s.required(C)
    # A bad file is left out of the listing and counted (#881); for the conversation recall must open, it is refused.
    path.write_text(json.dumps({**original,'scope':'other-domain','notes_floor':'cos'}))
    s.seen.clear()
    assert s.eligible(C) is None and s.skipped=={'recall_floor_mismatch':1}
    with pytest.raises(Unavailable,match='recall_floor_mismatch'):s.required(C)
    path.write_text(json.dumps({**original,'scope':[]}))
    s.seen.clear();s.skipped.clear()
    assert s.eligible(C) is None and s.skipped=={'recall_file_invalid':1}
    with pytest.raises(Unavailable,match='recall_file_invalid'):s.required(C)


D='c-bbbbbbbbbbbb'
def write(folder,cid,**extra):
    data=dict(id=cid,principal='robert',legacy=False,archived=False,scope='operate',notes_floor='guild/'+cid,**extra)
    (folder/(cid+'.json')).write_text(json.dumps(data))
    return data

def test_one_oversized_file_is_left_out_and_counted_not_fatal(tmp_path):
    # Staging, 9 Dec (#881): one conversation file over the old 16 KB cap made every recall refuse.
    from minimoi_portal.guild_ui import mc_recall
    s,folder=fixture(tmp_path)
    write(folder,D,documents=['x'*(mc_recall.METADATA_MAX+10)])
    (folder/'c-cccccccccccc.json').write_text('{not json')
    (folder/'c-dddddddddddd.json').write_text('['*200000)          # nesting json cannot parse: RecursionError, not fatal
    got=[c for c in (s.eligible(x) for x in (C,D,'c-cccccccccccc','c-dddddddddddd')) if c]
    assert [c['id'] for c in got]==[C]
    assert s.skipped=={'recall_file_too_large':1,'recall_file_unreadable':2}
    assert s.eligible(D) is None and s.skipped['recall_file_too_large']==1           # read once per recall
    with pytest.raises(Unavailable,match='recall_file_too_large'):s.required(D)

def test_a_real_sized_file_over_the_old_cap_is_read_and_only_recall_fields_are_kept(tmp_path):
    s,folder=fixture(tmp_path)
    write(folder,D,documents=[{'id':str(i),'name':'n'*200} for i in range(100)],turn_files=['t'*100]*100)
    assert (folder/(D+'.json')).stat().st_size>16384
    got={c['id']:c for c in (s.eligible(C),s.eligible(D))}
    assert set(got)=={C,D} and s.skipped=={}
    assert set(got[D])=={'id','principal','legacy','archived','notes_floor','scope'}
    # A file that grows with the chat (route turns, attachments) compares equal: no false "source changed".
    write(folder,D,documents=[],turn_files=['new'])
    assert s.required(D)==got[D]

def test_the_deadline_is_never_counted_as_a_skipped_file(tmp_path):
    s,folder=fixture(tmp_path);s.deadline=0
    with pytest.raises(Unavailable,match='recall_deadline'):s.eligible(C)


def test_a_slow_later_page_keeps_the_hits_already_found(tmp_path):
    # Grok, PR 883: a timeout on a later page must not throw away earlier hits; it is a time_limit, not a refusal.
    s,folder=fixture(tmp_path);s.deadline=time.monotonic()+5
    page=[dict(id=100,floor='guild/'+C,who='robert',author_kind='owner',created_at='2026-12-09',text='walrus',
               note_characters=6,match_offset=0,character_offset=0)]
    page+=[dict(id=99-i,floor='guild/not-a-conversation',who='robert',author_kind='owner',created_at='2026-12-01',
                text='walrus',note_characters=6,match_offset=0,character_offset=0) for i in range(23)]
    calls=iter([(1,100,page,None),[],Unavailable('recall_database_unavailable')])
    def run(work):
        value=next(calls)
        if isinstance(value,Exception):raise value
        return value
    s.run=run
    hits,boundary,position,exhausted,foreign=s.search(['walrus'],'c-ffffffffffff','r',None,0,6)
    assert [h['conversation_ref'] for h in hits]==[C] and position==24 and not exhausted and boundary==100


def test_recheck_has_its_own_time_after_a_search_kept_hits_at_its_limit(tmp_path):
    s,folder=fixture(tmp_path);s.checked={C:s.required(C)}
    s.current=lambda cid,request_id:None;s.current_scope=(C,'r')
    s.deadline=time.monotonic()-1                                       # the search's own time is used up
    s.recheck()                                                         # no recall_deadline: half a second of its own


def test_a_failed_query_drops_its_connection_so_the_next_one_starts_clean(tmp_path):
    s,_=fixture(tmp_path);s.deadline=time.monotonic()+5
    closed=[];s.conn=SimpleNamespace(close=lambda:closed.append(1))
    def work(q):raise Unavailable('recall_deadline')
    with pytest.raises(Unavailable,match='recall_deadline'):s.run(work)
    assert closed==[1] and s.conn is None
