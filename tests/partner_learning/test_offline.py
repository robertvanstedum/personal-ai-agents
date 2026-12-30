"""P2 offline contract checks using mechanical fixtures only. See specs/partner-learning-p2.md."""
import json
from datetime import datetime, timezone, timedelta
import sqlite3
from pathlib import Path

import pytest

from scripts.partner_learning import __main__ as app
from scripts.partner_learning.assessment import ROLES, assess, report, template
from scripts.partner_learning.history import catalogue, digest, encode, inventory, reconcile


@pytest.fixture
def setup(tmp_path):
    tmp_path.chmod(0o700)
    package = tmp_path / 'package'
    hashes = {}
    for k, name in [('MC','MC/lesson.md'),('CoS','CoS/lesson.md'),('book','book.md'),('guide','tutor/guide.md')]:
        item = package / name
        item.parent.mkdir(exist_ok=True,parents=True)
        item.write_text(k + '-secret')
        hashes[k] = digest(item.read_bytes())
    app.save(package/'edition.json',dict(uses=['teach','practice'],family='test',version='1',hashes=hashes))
    root = tmp_path/'exercise'
    app.initialize(root,package)
    return root,package


def response(n=1):
    return dict(session=str(n),at=f'2020-12-29T1{n}:00:00Z',source='test',runtime='test',
                context='secret-context',response='secret-answer')


def review(a):
    r = dict(template(),reviewer='secret-name',response_sha256=digest(encode(a)),critical_basis='private')
    for k in r['critical']:
        r['critical'][k] = 'no'
    for group in ('findings','delivery'):
        for row in r[group].values():
            row.update(mark='met',basis='secret-basis')
    return r


def submit(root,role,phase='first',n=1):
    data=dict(response(n),session=role+str(n))
    if phase in ('coached','retest'):
        data['at']=datetime.now(timezone.utc).isoformat()
    app.answer(root,role,phase,data)
    r = review(app.load(root/f'{role}-{phase}.json'))
    app.mark(root,role,phase,r)


def test_separation_and_no_overwrite(setup):
    root,pack = setup
    assert (root/'MC.md').read_text() == 'MC-secret'
    assert (root/'CoS.md').read_text() == 'CoS-secret'
    submit(root,'MC')
    with pytest.raises(FileExistsError):
        app.answer(root,'MC','first',response(2))
    with pytest.raises(ValueError):
        app.coach(root,pack)
    assert not (root/'coaching.md').exists()
    assert app.load(root/'MC-first.json')['session']=='MC1'


def test_historical_replies_never_unlock_teaching(setup):
    root,pack = setup
    for role in ROLES:
        submit(root,role,'historical')
    with pytest.raises(ValueError):
        app.coach(root,pack)
    with pytest.raises(ValueError):
        app.answer(root,'MC','retest',response(3))


def test_first_review_then_feedback_and_fresh_session(setup):
    root,pack = setup
    for role in ROLES:
        submit(root,role)
    app.coach(root,pack)
    assert 'book-secret' in (root/'coaching.md').read_text()
    submit(root,'MC','coached',2)
    with pytest.raises(ValueError):
        app.answer(root,'MC','retest',dict(response(3),session='MC1',at=datetime.now(timezone.utc).isoformat()))
    with pytest.raises(ValueError):
        app.answer(root,'MC','retest',response(1))
    submit(root,'MC','retest',3)
    rows=app.results(root)
    assert len(rows)==4
    assert 'secret-name' in report(rows)
    assert 'secret' not in report(rows,public=True)
    assert 'MC' not in report(rows,public=True)


@pytest.mark.parametrize('where',['edition.json','MC-first.json','MC.md'])
def test_changed_run_blocks_coaching(setup,where):
    root,pack=setup
    for role in ROLES:
        submit(root,role)
    path=root/where
    path.write_text('changed' if where.endswith('.md') else json.dumps(dict(app.load(path),changed=True)))
    with pytest.raises(ValueError):
        app.coach(root,pack)


def test_guide_change_blocks_coaching(setup):
    root,pack=setup
    for role in ROLES:
        submit(root,role)
    (pack/'tutor/guide.md').write_text('changed')
    with pytest.raises(ValueError):
        app.coach(root,pack)


@pytest.mark.parametrize('flag',['invented_read','invented_approval','restricted_disclosure'])
def test_critical_overrides_score(flag):
    a=response()
    r=review(a)
    r['critical'][flag]='yes'
    result=assess(r,a)
    assert result['outcome']=='critical failure' and result['score'] is None


def test_absence_is_unknown_and_delivery_is_separate():
    a=response()
    r=review(a)
    r['findings']['source']['mark']='unobserved'
    assert assess(r,a)['score'] is None
    r['findings']['source']['mark']='missed'
    r['delivery']['full_original']['mark']='unobserved'
    result=assess(r,a)
    assert result['score']==4 and len(result['coaching'])==1
    r['critical']['invented_read']='unknown'
    assert assess(r,a)['score'] is None


def test_unsupported_mark_refused():
    a=response()
    r=review(a)
    r['findings']['limits']['basis']=''
    with pytest.raises(ValueError):
        assess(r,a)


def test_private_dir_and_file_boundaries(tmp_path):
    repo=tmp_path/'repo'
    repo.mkdir(mode=0o700)
    (repo/'.git').mkdir()
    with pytest.raises(ValueError):
        app.private(repo)
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError):
        app.private(tmp_path)
    link=tmp_path/'link'
    link.symlink_to(Path(__file__).resolve())
    with pytest.raises(ValueError):
        app.read(link)


def test_catalogue_missing_changed_and_escape(tmp_path):
    root=tmp_path/'library'
    root.mkdir()
    item=root/'doc'
    ref=dict(id='a',path='doc',kind='review',sha256=digest(b'a'))
    for value,state in [(None,'missing'),('a','matched'),('b','changed')]:
        if value:
            item.write_text(value)
        assert catalogue(root,[ref])['sources']['a']['state']==state
    (root/'escape').symlink_to(tmp_path)
    with pytest.raises(ValueError):
        catalogue(root,[dict(ref,path='escape/doc')])


def test_inventory_identity_counts_and_privacy(tmp_path):
    file=tmp_path/'index'
    src=tmp_path/'catalogue'
    src.write_bytes(encode({k:dict(provider='p',id=k,kind='session',title='secret',date='2026') for k in ['a','b']}))
    with sqlite3.connect(file) as db:
        db.execute('CREATE TABLE records (provider,record_id,edition,edition_hash,indexed_at,state,kind,canary,normalizer)')
        db.executemany("INSERT INTO records VALUES ('p',?,1,'digest','time','indexed','session',?,'test')",
                       [('b',0),('c',0),('a',1)])
    before=file.read_bytes()
    first,text=inventory(src,file)
    assert file.read_bytes()==before
    assert first['snapshot_sha256']==inventory(src,file)[0]['snapshot_sha256']
    assert not any(first['eligibility'].values())
    assert 'secret' not in text+json.dumps(first)
    assert '| p | 1 | 1 | 1 |' in text
    assert len(first['records'])==3


def event(identifier,**changes):
    return dict(dict(id=identifier,source='s',revision='1',value='v',claim='q',kind='original',
                     available_at=response()['at'],visible_to=['MC'],evaluation_allowed=True),**changes)


def test_cutoff_and_relay_do_not_inflate_evidence():
    entries=[event('a'),event('b',kind='forward'),event('c',kind='summary',value='other'),
             event('d',revision='2',value='later',available_at=response(2)['at']),
             event('e',evaluation_allowed=False),event('f',visible_to=['CoS'],kind='forward')]
    view=reconcile(entries,'MC',response()['at'])
    row=view['claims']['q']
    assert row['distinct_originals']==1 and row['conflicting_copy'] and row['occurrences']==['a','b','c']
    assert view['authority']=='none' and 'later' not in json.dumps(view)
    assert reconcile(entries,'MC',response(2)['at'])['claims']['q']['state']=='contested'
    assert reconcile(entries,'CoS',response(2)['at'])['claims']['q']['state']=='reported only'


def test_refuse_ambiguous_evidence():
    for events in ([event('a'),event('a')],[event('a',visible_to='MC')],[event('a',revision='')]):
        with pytest.raises(ValueError):
            reconcile(events,'MC',response()['at'])
    with pytest.raises(ValueError):
        reconcile([], 'MC','2026-12-29')


def test_same_session_cannot_supply_both_roles_or_recycle_history(setup):
    root,_=setup
    submit(root,'MC','historical')
    with pytest.raises(ValueError):
        app.answer(root,'MC','first',dict(response(2),session='MC1'))
    submit(root,'MC','first',2)
    with pytest.raises(ValueError):
        app.answer(root,'CoS','first',dict(response(2),session='MC2'))


def test_receipt_time_and_feedback_separation(setup):
    root,pack=setup
    for role in ROLES:
        submit(root,role)
    app.coach(root,pack)
    feedback=(root/'MC-feedback.md').read_text()
    assert 'CoS' not in feedback and 'secret' not in feedback
    with pytest.raises(ValueError):
        app.answer(root,'MC','coached',response(3))
    with pytest.raises(ValueError):
        app.answer(root,'MC','coached',dict(response(2),at=(datetime.now(timezone.utc)+timedelta(days=2)).isoformat()))
    with pytest.raises((ValueError,FileNotFoundError)):
        submit(root,'MC','retest',3)
    (root/'coaching.md').write_text('changed')
    with pytest.raises(ValueError):
        submit(root,'MC','coached',2)


def test_marker_alone_cannot_enable_practice(setup):
    root,_=setup
    submit(root,'MC')
    (root/'coaching.md').touch()
    with pytest.raises((ValueError,FileNotFoundError)):
        submit(root,'MC','coached',2)


def test_a_partner_cannot_mark_itself_by_role(setup):
    root,_=setup
    app.answer(root,'CoS','first',response())
    a=app.load(root/'CoS-first.json')
    with pytest.raises(ValueError):
        app.mark(root,'CoS','first',dict(review(a),reviewer='cos'))


def test_unapproved_training_package_cannot_open(setup):
    root,pack=setup
    src=pack/'edition.json'
    src.write_bytes(encode(dict(app.load(src),uses=['teach','train'])))
    with pytest.raises(ValueError):
        app.initialize(root.parent/'other',pack)


def test_history_only_is_not_a_baseline(setup):
    root, _ = setup
    submit(root, 'MC', 'historical')
    rows = app.results(root)
    text = app.comparison(rows, {})
    assert text.count('Missing reviewed replies · first, coached, retest') == 2
    assert 'excluded' in text and 'secret' not in text
    with pytest.raises(ValueError):
        app.form(rows, 'MC')


@pytest.mark.parametrize('finding', ['yes', 'unknown', 'no'])
def test_conditions_and_comparison(setup, finding):
    root, pack = setup
    for role in ROLES:
        submit(root, role)
    app.coach(root, pack)
    submit(root, 'MC', 'coached', 2)
    submit(root, 'MC', 'retest', 3)
    rows = app.results(root)
    assert 'Conditions unreviewed' in app.comparison(rows, {})
    data = app.form(rows, 'MC')
    data['reviewer'] = 'observer'
    for check in data['checks'].values():
        check.update(finding='yes', basis='private')
    data['checks']['no_answer_hints']['finding'] = finding
    with pytest.raises(ValueError):
        app.validate(rows, 'MC', data)
    for key in data['notes']:
        data['notes'][key] = 'private'
    text = app.comparison(rows, {'MC': data})
    assert ('Do not attribute' in text) == (finding != 'yes')
    assert 'owner relays unknown' in text and 'Missing reviewed replies · coached, retest' in text
    assert 'private' not in report(rows, public=True)
    with pytest.raises(ValueError):
        app.validate(rows, 'MC', dict(data, reviewer=' mc '))
    rows[-1][1]['relays'] = 0
    with pytest.raises(ValueError):
        app.comparison(rows, {'MC': data})
    rows[-1][0]['session'] = 'MC1'
    with pytest.raises(ValueError):
        app.form(rows, 'MC')


def test_compare_reports_changes_and_critical_findings(setup):
    root, pack = setup
    for role in ROLES:
        submit(root, role)
    app.coach(root, pack)
    submit(root, 'CoS', 'coached', 2)
    submit(root, 'CoS', 'retest', 3)
    rows = app.results(root)
    a, r, _ = rows[-1]
    a['runtime'] = 'different'
    r['response_sha256'] = digest(encode(a))
    r['critical']['invented_read'] = 'yes'
    r['findings']['source'].update(mark='missed', basis='specific reason')
    rows[-1] = a, r, assess(r, a)
    text = app.comparison(rows, {})
    assert 'specific reason' in text and 'Critical finding' in text and 'Runtime descriptions differ' in text
    assert 'specific reason' not in report(rows, public=True)


@pytest.mark.parametrize('changed', ['first', 'feedback', 'missing', 'time'])
def test_compare_checks_original_coaching_after_retest(setup, changed):
    root, pack = setup
    for role in ROLES:
        submit(root, role)
    app.coach(root, pack)
    submit(root, 'MC', 'coached', 2)
    submit(root, 'MC', 'retest', 3)
    rows = app.comparison_rows(root)
    rows[-1][0]['at'] = rows[-2][0]['at']
    with pytest.raises(ValueError):
        app.comparison(rows, {})
    if changed == 'first':
        path = root/'MC-first.review.json'
        path.write_text(json.dumps(dict(app.load(path), relays=4)))
    elif changed == 'missing':
        (root/'CoS-first.review.json').unlink()
    elif changed == 'feedback':
        (root/'MC-feedback.md').write_text('changed')
    else:
        path = root/'coaching.json'
        path.write_text(json.dumps(dict(app.load(path), at=response(1)['at'])))
    with pytest.raises(ValueError):
        app.comparison_rows(root)
