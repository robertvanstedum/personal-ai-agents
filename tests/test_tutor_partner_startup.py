"""Tutor access is off by default, and a wrong setting leaves the partner running: design section 6, step 8."""
import json
import logging
import sys
from unittest.mock import MagicMock
from types import SimpleNamespace

from flask import Flask
import pytest

from core import names
from core.domain_api.provision import provision_source_keys, provision_tutor_keys, write_private
from core.domain_operations.owner_choice import cos_recent
from core.domain_operations.partner_access import cos_turn, mc_turn
from core.domain_operations.partner_startup import FILE, KEYS, STATE, owner_ids, start_partner
from core.domain_operations.tutor_sources import CosTurns
from domains.cos import history

SOURCES = '/internal/domain-api/v1/german/sources'


class Setup:
    def __init__(self, root):
        self.keys, self.state = root / 'keys', root / 'state'
        self.keys.mkdir(mode=0o700)
        self.state.mkdir(mode=0o700)
        self.where = dict(environment='staging', installation='production')
        for make in (provision_tutor_keys, provision_source_keys):
            make(self.keys, principal=names.principal(), numeric_user_id=71, **self.where)
        self.good = dict(self.where, seat='cos', owner_id=71, other_partner_may_read=True,
                         tutors=dict(german=['127.0.0.1', 8767], portuguese=['127.0.0.1', 8770]))
        self.history = history.History(root / 'history', 'staging')
        self.environ = {KEYS: str(self.keys), STATE: str(self.state)}
        self.write()

    def write(self, **changes):
        write_private(self.keys / FILE, dict(self.good, **changes))

    def start(self, environ=None, environment='staging', seat='cos'):
        self.app = Flask('host')
        return start_partner(seat, self.app, self.environ if environ is None else environ, environment=environment,
                             reader=CosTurns(self.history), recent=cos_recent(self.history),
                             turn=lambda owners: cos_turn(owners, history.backend_session))

    def serves_sources(self):
        return self.app.test_client().post(SOURCES, json={}).status_code != 404


@pytest.fixture
def setup(tmp_path):
    return Setup(tmp_path)


def test_with_no_setting_nothing_happens(setup, caplog):
    caplog.set_level(logging.DEBUG)
    assert setup.start({}) is None
    assert not caplog.records and not setup.serves_sources() and not list(setup.state.iterdir())


def test_good_settings_give_the_tool_the_stop_sender_and_the_route(setup):
    on = setup.start()
    assert set(on.access.partner.clients) == {'german', 'portuguese'} and on.access.partner.stops is on.stops
    assert setup.app.test_client().post(SOURCES, json={}).status_code == 401
    source = on.access.partner.authorize_save.__self__
    assert source.allowed('mc', 'any') is True and source.allowed('ea', 'any') is False
    setup.write(other_partner_may_read=False)
    source = setup.start().access.partner.authorize_save.__self__
    assert source.allowed('cos', 'any') is True and source.allowed('mc', 'any') is False


@pytest.mark.parametrize('setting,change', [
    ('seat', dict(seat='mc')), ('environment', dict(environment='dev')), ('environment', dict(environment='prod')),
    ('installation', dict(installation='secret-place')), ('owner_id', dict(owner_id='71')), ('owner_id', dict(owner_id=0)),
    ('other_partner_may_read', dict(other_partner_may_read='yes')), ('tutors', dict(tutors={'german': ['127.0.0.1', 1]})),
    ('tutors', dict(tutors=dict(german=['secret-place', 8767], portuguese=['127.0.0.1', 8770]))),
    ('tutors', dict(tutors=dict(german=['127.0.0.1', 8767], portuguese=['minimoi-portuguese', 8770]))),
    ('tutors', dict(owner_id=72)), (FILE, dict(extra='secret-place'))])
def test_a_wrong_setting_is_named_and_never_shown(setup, caplog, setting, change):
    setup.write(**change)
    assert setup.start() is None and not setup.serves_sources()
    line, = [record.getMessage() for record in caplog.records]
    assert line == f'tutor access for cos stays off: {setting} is missing or wrong'
    assert str(setup.keys) not in line and 'secret-place' not in line


def test_production_is_served_when_the_host_and_the_file_both_name_it(setup, caplog):
    where, who = dict(environment='prod', installation=setup.good['installation']), dict(principal=names.principal(), numeric_user_id=setup.good['owner_id'])
    provision_tutor_keys(setup.keys, **where, **who)
    provision_source_keys(setup.keys, **where, **who)
    setup.history.environment = 'prod'
    assert setup.start(environment='prod') is None and 'environment is missing or wrong' in caplog.text      # the file says staging
    setup.write(environment='prod')
    assert setup.start(environment='staging') is None
    on = setup.start(environment='prod')
    assert on.access.partner.authorize_save.__self__.environment == 'prod' and setup.serves_sources()


def test_each_missing_piece_is_named(setup, caplog):
    def said():
        text = caplog.records[-1].getMessage()
        caplog.clear()
        return text.split(': ')[1].split(' is ')[0]
    assert setup.start({KEYS: str(setup.keys)}) is None and said() == STATE
    assert setup.start({STATE: str(setup.state)}) is None and said() == KEYS
    assert setup.start({KEYS: str(setup.keys), STATE: str(setup.keys / 'inside')}) is None and said() == STATE
    assert setup.start(environment='prod') is None and said() == 'environment'
    for field in setup.good:
        write_private(setup.keys / FILE, {k: v for k, v in setup.good.items() if k != field})
        assert setup.start() is None and said() == field
    setup.write()
    for path, name in ((setup.keys, KEYS), (setup.state, STATE), (setup.keys / FILE, FILE)):
        mode = path.stat().st_mode
        path.chmod(0o755)
        assert setup.start() is None and said() == name
        path.chmod(mode & 0o777)
    (setup.keys / 'callers/cos/german.staging.json').unlink()
    assert setup.start() is None and said() == 'callers'
    (setup.keys / FILE).unlink()
    assert setup.start() is None and said() == FILE


def test_a_link_or_a_data_folder_is_not_accepted(setup, tmp_path, caplog):
    link = tmp_path / 'link'
    link.symlink_to(setup.keys)
    assert setup.start({KEYS: str(link), STATE: str(setup.state)}) is None
    data = tmp_path / 'data'
    data.mkdir(mode=0o700)
    assert setup.start({KEYS: str(data), STATE: str(setup.state)}) is None
    assert all(KEYS in record.getMessage() for record in caplog.records)


def test_notes_of_another_owner_are_refused():
    assert owner_ids(71) == {'71', names.principal()}
    with pytest.raises(ValueError):
        mc_turn('72', owner_ids(71))


@pytest.fixture
def cos(monkeypatch):
    """The scheduler module. Loading it starts its work, so its polling and its jobs are switched off first."""
    for name, value in dict(DATABASE_URL='postgresql://u:p@127.0.0.1:1/none', DISABLE_TELEGRAM_POLL='1',
                            COS_BACKGROUND_JOBS='0', MINIMOI_ROLE='standby', COS_BACKEND_TYPE='grok').items():
        monkeypatch.setenv(name, value)
    # The scheduler library is in her image, not in the test requirements.
    for name in ('', '.schedulers', '.schedulers.background', '.triggers', '.triggers.cron', '.triggers.interval'):
        monkeypatch.setitem(sys.modules, 'apscheduler' + name, MagicMock())
    sys.modules.pop('domains.cos.chief_of_staff', None)
    import domains.cos.chief_of_staff as module
    yield module
    sys.modules.pop('domains.cos.chief_of_staff', None)


def test_chief_of_staff_starts_the_same_without_settings(setup, monkeypatch, cos):
    bindings = SimpleNamespace(on_stop=None)
    app = Flask('listener')
    monkeypatch.setattr(cos, '_bindings', bindings)
    monkeypatch.setattr(cos, '_history', setup.history)
    monkeypatch.delenv(KEYS, raising=False)
    monkeypatch.delenv(STATE, raising=False)
    assert cos._tutor_tool(app) is None and bindings.on_stop is None and 'partner_sources' not in app.blueprints
    for name, value in setup.environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv('COS_STORE_ENVIRONMENT', 'dev')      # the file says staging
    assert cos._tutor_tool(app) is None and bindings.on_stop is None
    monkeypatch.setenv('COS_STORE_ENVIRONMENT', 'staging')
    tool = cos._tutor_tool(app)
    assert tool is not None and bindings.on_stop == tool.partner.stops.stop and 'partner_sources' in app.blueprints


@pytest.mark.parametrize('on', [False, True])
def test_a_fault_in_the_tutor_code_cannot_stop_chief_of_staffs_listener(setup, monkeypatch, cos, on):
    app = Flask('listener')
    monkeypatch.setattr(cos, '_history', setup.history)
    monkeypatch.setattr(cos, '_bindings', SimpleNamespace(on_stop=None))
    for name in (KEYS, STATE):
        monkeypatch.setenv(name, setup.environ[name]) if on else monkeypatch.delenv(name, raising=False)
    # An import of any of these now fails, as it would with a fault in the module.
    for name in ('partner_startup', 'partner_access', 'owner_choice', 'tutor_sources'):
        monkeypatch.setitem(sys.modules, 'core.domain_operations.' + name, None)
    assert cos._tutor_tool(app) is None and cos._bindings.on_stop is None


def test_master_craftsman_starts_the_same_without_settings(setup, monkeypatch, tmp_path):
    from minimoi_portal.guild_ui import mc_tools_wiring as wiring
    monkeypatch.setattr(wiring, '_TUTOR_STOPS', [])
    services = SimpleNamespace(floor=SimpleNamespace(floor='shop'),
                               store=SimpleNamespace(folder=str(tmp_path / 'chats'), path='x'))
    cfg, app = dict(principal='71', environment='staging'), Flask('portal')
    assert wiring._tutor_tool(app, {}, services, cfg) is None
    setup.write(seat='mc')
    assert wiring._tutor_tool(app, setup.environ, services, dict(cfg, principal='72')) is None
    assert not wiring._TUTOR_STOPS and 'partner_sources' not in app.blueprints
    tool = wiring._tutor_tool(app, setup.environ, services, cfg)
    assert wiring._TUTOR_STOPS == [tool.partner.stops] and 'partner_sources' in app.blueprints
