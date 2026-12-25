from dataclasses import replace
import pytest
from core.shared_files.planning_sources import demo, Row, select

def test_parity():
    x=demo()
    assert len(x['branch'].rows)==35
    for src,rev in [('branch','4'),('working','7')]:
        snap=x[src]
        hit,=select(snap,'harbor-01')
        assert hit.revision==rev
        assert select(snap,'PIER LEDGER')==(hit,)
    assert not select(x['published'],'harbor-01')
    assert not select(replace(x['working'], rows=()),'pier')
    with pytest.raises(LookupError):
        select(None,'pier')

@pytest.mark.parametrize('bad',[float('nan'),float('inf'),-1,True,10**400])
def test_clock(bad):
    with pytest.raises(ValueError):
        select(replace(demo()['working'],checked=bad),'pier')

def test_duplicate():
    s=demo()['branch']
    with pytest.raises(ValueError) as exc:
        select(replace(s,rows=s.rows+s.rows),'pier')
    assert 'harbor' not in str(exc.value).lower()

def test_ambiguity():
    s=demo()['branch']
    assert select(replace(s,rows=s.rows[::-1]),'initiative')==s.rows
