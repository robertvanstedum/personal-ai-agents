"""Mechanical record validation only. See specs/partner-evidence-p2.md."""
import pytest

from scripts.partner_learning.history import digest, encode
from scripts.partner_learning.opening import INSTRUCTION, opening


def fixture(role):
    header = dict(format='minimoi-session-turns/1',provider='minimoi-'+role.lower(),
                  source_sha256='a'*64,omitted={},malformed_lines=0,redacted_turns=0)
    tags = [('human','owner','mc:owner'),('system','guild_platform','mc:platform'),
            ('assistant','master_craftsman','mc:agent')] if role == 'MC' else [
                ('human','owner','cos:user_text'),('assistant','cos','cos:reply_text')]
    rows = [header]
    for n,(speaker,who,basis) in enumerate(tags,1):
        text = 'private-'+str(n)
        rows.append(dict(speaker=speaker,basis=basis,ordinal=n,text=text,sha256=digest(text.encode()),
                         attrs=dict(who=who,ts=f'2026-01-01T00:00:0{n}Z',turn='t',seq=n)))
    sheet = INSTRUCTION + rows[1]['text']
    if role == 'MC':
        sheet += '\n\nPlatform message\n\n' + rows[2]['text']
    return rows, (sheet+'\n').encode()


def pin(rows):
    raw = b'\n'.join(map(encode,rows))
    return raw, dict(edition_sha256=digest(raw),source_sha256='a'*64,reply_row=len(rows)-1,
                     opening_rows=list(range(1,len(rows)-1)),input_hashes=[r['sha256'] for r in rows[1:-1]],
                     reply_time=rows[-1]['attrs']['ts'],reply_sha256=rows[-1]['sha256'])


@pytest.mark.parametrize('role',['MC','CoS'])
def test_visible_prefix_only(role):
    rows, sheet = fixture(role)
    raw, ref = pin(rows)
    assert opening(raw,role,ref,sheet,'2026-01-01T00:00:00Z')['recorded_rows'] == []
    view = opening(raw,role,ref,sheet,ref['reply_time'])
    assert len(view['recorded_rows']) == len(rows)-2
    assert ref['reply_sha256'].encode() not in encode(view) and b'private-' not in encode(view)
    final = opening(raw,role,ref,sheet,'2026-01-01T00:00:04Z',include_reply=True)
    assert len(final['recorded_rows']) == len(rows)-1 and final['authority'] == 'none'
    for content, handout in [(raw+b' ',sheet),(raw,sheet+b' ')]:
        with pytest.raises(ValueError):
            opening(content,role,ref,handout,ref['reply_time'])


@pytest.mark.parametrize('role,row,key,value',[
    ('MC',0,'omitted',{'x':1}),('CoS',0,'redacted_turns',1),('MC',1,'speaker','assistant'),
    ('CoS',2,'turn','other'),('MC',2,'seq',7),('MC',3,'ts','2026-01-01T00:00:00Z'),
    ('MC',2,'text','other'),('MC',2,'basis','other'),('MC',3,'who','owner'),
    ('CoS',0,'provider','minimoi-mc'),('CoS',2,'ordinal',7)])
def test_invalid_window(role,row,key,value):
    rows,sheet = fixture(role)
    target = rows[row] if key in rows[row] else rows[row]['attrs']
    target[key] = value
    raw,ref = pin(rows)
    with pytest.raises(ValueError):
        opening(raw,role,ref,sheet,ref['reply_time'])


def test_tied_times_keep_reply_out_and_require_digest():
    rows,sheet = fixture('CoS')
    rows[1]['attrs']['ts'] = rows[2]['attrs']['ts']
    raw,ref = pin(rows)
    assert not opening(raw,'CoS',ref,sheet,ref['reply_time'])['recorded_rows']
    assert len(opening(raw,'CoS',ref,sheet,'2026-01-01T00:00:03Z')['recorded_rows']) == 1
    rows[0]['source_sha256'] = None
    raw,ref = pin(rows)
    with pytest.raises(ValueError):
        opening(raw,'CoS',dict(ref,source_sha256=None),sheet,ref['reply_time'])


def export(rows,role):
    rows[0]['source_id'] = 'e:c'
    if role == 'MC':
        turns = [dict(note_id=r['attrs']['seq'],who=r['attrs']['who'],author_kind=r['basis'][3:],
                      created_at=r['attrs']['ts'].replace('Z','.500Z'),text=r['text']) for r in rows[1:]]
        return dict(schema='minimoi.mc-conversation/1',source_id='e:c',instance='e',
                    conversation_id='c',legacy=False,turns=turns)
    meta = dict(schema='minimoi.cos.conversation/1',private=False,data_scope='personal',
                conversation_id='c',environment='e')
    pending = dict(status='pending',turn_id='t',seq=1,conversation_id='c',user_text=rows[1]['text'],
                   created_at='2026-01-01T00:00:01.500Z')
    rows[2]['attrs']['seq'] = 1
    answered = dict(pending,status='answered',reply_text=rows[2]['text'],answered_at='2026-01-01T00:00:02.500Z')
    return dict(schema='minimoi.cos-conversation-export/1',source_id='e:c',environment='e',
                conversation_id='c',conversation=encode(meta).decode(),
                turns='\n'.join(encode(x).decode() for x in [pending,answered]))


def from_source(rows,sheet,doc,role,cutoff):
    source = encode(doc)
    rows[0]['source_sha256'] = digest(source)
    raw,ref = pin(rows)
    ref['source_sha256'] = digest(source)
    return opening(raw,role,ref,sheet,cutoff,include_reply=True,source=source)


@pytest.mark.parametrize('role',['MC','CoS'])
def test_export_precision(role):
    rows,sheet = fixture(role)
    doc = export(rows,role)
    for index in range(1,len(rows)):
        for fraction,expected in [('499999',index-1),('500000',index)]:
            cutoff = f'2026-01-01T00:00:0{index}.{fraction}Z'
            view = from_source(rows,sheet,doc,role,cutoff)
            assert len(view['recorded_rows'])==expected
            assert b'private-' not in encode(view)
            raw,ref = pin(rows)
            ref['source_sha256'] = rows[0]['source_sha256']
            assert len(opening(raw,role,ref,sheet,cutoff,include_reply=True)['recorded_rows'])==index-1
            with pytest.raises(ValueError):
                opening(raw,role,ref,sheet,cutoff,source=encode(doc)+b' ')


@pytest.mark.parametrize('key,value',[('who','other'),('note_id',88),('text','other'),
                                      ('created_at','2026-01-01T00:00:09Z'),('voice','asr')])
def test_mismatched_mc_source(key,value):
    rows,sheet = fixture('MC')
    doc = export(rows,'MC')
    doc['turns'][0][key] = value
    with pytest.raises(ValueError):
        from_source(rows,sheet,doc,'MC',rows[-1]['attrs']['ts'])


@pytest.mark.parametrize('key,old,new',[('turns','answered','pending'),('turns','private-1','other'),
                                        ('conversation','false','true'),('conversation','personal','other')])
def test_mismatched_cos_source(key,old,new):
    rows,sheet = fixture('CoS')
    doc = export(rows,'CoS')
    doc[key] = doc[key].replace(old,new)
    with pytest.raises((ValueError,KeyError)):
        from_source(rows,sheet,doc,'CoS',rows[-1]['attrs']['ts'])


def test_refuse_unsupported_fraction():
    rows,sheet = fixture('MC')
    doc = export(rows,'MC')
    doc['turns'][0]['created_at'] = '2026-01-01T00:00:01.5000009Z'
    with pytest.raises(ValueError):
        from_source(rows,sheet,doc,'MC','2026-01-01T00:00:01.500000Z')


def test_pending_and_answer_must_share_sequence():
    rows,sheet = fixture('CoS')
    doc = export(rows,'CoS')
    first,last = doc['turns'].splitlines()
    doc['turns'] = first + '\n' + last.replace('"seq": 1','"seq": 2')
    rows[2]['attrs']['seq'] = 2
    with pytest.raises(ValueError):
        from_source(rows,sheet,doc,'CoS',rows[-1]['attrs']['ts'])
