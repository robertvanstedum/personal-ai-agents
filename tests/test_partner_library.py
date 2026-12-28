from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from core import names, platform_ids as ids
from core.domain_operations.curator_returns import Finding
from core.domain_operations.return_context import Conversation
from domains.curator import preferences_store as prefs
from domains.curator.library_intake import LibraryIntake
from domains.curator.partner_library import PartnerLibrary


def example(folder):
    path = folder / 'curator_preferences.json'
    intake = LibraryIntake(path, history_path=folder / 'curator_history.json')
    url = 'https://example.test/news'
    intake.capture(principal=names.principal(), on_record=True, operation_id='legacy',
                   url=url, title='An example', comment='My original comment')
    install = names.check_installation_settings(seats_installation="staging", work_threads="staging")
    def reader(partner):
        return Conversation(install, 'staging', names.principal(), partner, ids.make('cnv'))
    def library():
        return PartnerLibrary(intake, installation=install, environment='staging',
                              allowed=lambda actor, action: True,
                              findings=lambda source: [Finding(source, 'later', 'new detail', True),
                                                        Finding(source, 'before', 'obsolete', False)])
    first = dict(origin=reader('cos'), url=url, operation_id='op1',
                 turn_id=ids.make('trn'), reason='For rebuttal')
    a = library().save(**first)
    assert library().save(**first) == a
    b = library().save(**dict(first, origin=reader('mc'), operation_id='op2',
                              turn_id=ids.make('trn'), reason='German vocabulary'))
    assert a != b
    for actor, term in [('cos', 'vocabulary'), ('mc', 'rebuttal'), ('cos', url), ('mc', 'example')]:
        response = library().get(reader(actor), term)
        assert [x.reference for x in response.occasions] == [a, b]
        assert [c.text for c in response.evidence.comments] == ['My original comment']
        assert [f.evidence for f in response.evidence.findings] == ['new detail']
    return library, first, path


def test_returns(tmp_path, monkeypatch):
    monkeypatch.setattr(prefs, 'writer_domain', lambda: 'Linux:synthetic')
    library, first, path = example(tmp_path)
    before = path.read_bytes()
    for change in [dict(reason='changed'), dict(title='changed'), dict(url='https://example.test/new'),
                   dict(origin=replace(first['origin'], principal='guest'))]:
        with pytest.raises(ValueError):
            library().save(**dict(first, **change))
    denied = library()
    denied.allowed = lambda actor, action: False
    with pytest.raises(ValueError):
        denied.get(first['origin'], 'example')
    with pytest.raises(ValueError):
        denied.save(**first)
    assert path.read_bytes() == before
    with prefs.locked(path):
        data = prefs.load(path)
        data['feedback_history'].clear()
        prefs.write(path, data)
    assert library().get(first['origin'], 'example') is None
    with pytest.raises(ValueError):
        library().save(**first)


def test_concurrent_new_source(tmp_path, monkeypatch):
    monkeypatch.setattr(prefs, 'writer_domain', lambda: 'Linux:synthetic')
    library, first, path = example(tmp_path)
    req = dict(first, operation_id='new', url='https://example.test/different', title='Fresh')
    with ThreadPoolExecutor(2) as workers:
        a, b = workers.map(lambda _: library().save(**req), range(2))
    assert a == b
    assert [i.reference for i in library().get(first['origin'], 'Fresh').occasions] == [a]
