"""Switching the partners on is one opt-in layer, one key folder and one flag for each agent."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest
import yaml

from core.domain_operations.partner_startup import KEYS, STATE, _settings
from core.domain_operations.tutor_settings import _settings as tutor_settings, load_trial
from core.domain_api.provision import rights_path
from core.domain_api.admission import RightsStore
from scripts.domain_api import tutor_rights
from scripts.domain_api.set_up_partner_tutors import main

ROOT = Path(__file__).resolve().parents[1]
LAYER = yaml.safe_load((ROOT / 'docker-compose.partner-tutors.yml').read_text())['services']


def _mounts(service):
    return {m['target']: m for m in LAYER[service].get('volumes', ())}


def _folder(mount):
    return mount['source'].rsplit('}/', 1)[1]


def test_the_folders_fit_the_layer_and_the_start_up_code(tmp_path, monkeypatch, capsys):
    root = tmp_path / 'partner-tutors'
    base = ['--root', str(root), '--environment', 'prod', '--owner-id', '71']
    assert main([*base, '--days', '90']) == 0
    said = capsys.readouterr().out
    assert set(said.splitlines()[0].split()[1:]) == {_folder(m) for s in LAYER for m in _mounts(s).values()}
    monkeypatch.setenv('MINIMOI_ENV', LAYER['german']['environment']['MINIMOI_ENV'])
    for tutor in ('german', 'portuguese'):
        settings = load_trial(tutor, str(root / tutor))
        assert settings['environment'] == 'prod' and settings['owner_id'] == 71
        _, cfg = tutor_settings(str(root / tutor), tutor)
        assert cfg['hosts'] == dict(cos=['cos-scheduler', 8771], mc=['portal', 5001])
    for seat in ('cos', 'mc'):
        _settings({KEYS: str(root / seat), STATE: str(root / (seat + '-state'))}, seat, 'prod')
    # Nobody holds another's key, and no secret is shown.
    held = {p.name: {json.loads(f.read_text()).get('secret_hex') for f in p.rglob('*.json')} - {None} for p in root.iterdir()}
    assert not held['cos'] & held['mc'] and not held['german'] & held['portuguese']
    assert all(len(held[s] & held[t]) == 2 for s in ('cos', 'mc') for t in ('german', 'portuguese'))
    assert not any(secret in said for secrets in held.values() for secret in secrets)
    assert all(not p.stat().st_mode & 0o077 for p in root.rglob('*'))
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}
    for bad in ([*base, '--days', '90'], [*base[:-1], '0', '--days', '9'], [*base, '--days', '91']):
        with pytest.raises(SystemExit):
            main(bad)
    assert before == {p: p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_rights_in_one_tutors_folder_can_be_withdrawn_and_renewed(tmp_path, capsys):
    root = tmp_path / 'partner-tutors'
    main(['--root', str(root), '--environment', 'prod', '--owner-id', '71', '--days', '1'])
    store = RightsStore(rights_path(root / 'german', domain='german', installation='production', environment='prod'))
    use = lambda action, *more: tutor_rights.main([action, '--root', str(root / 'german'), '--tutor', 'german', '--environment', 'prod', *more])
    first = store.load('cos-german-prod')
    assert use('withdraw') == 0 and store.load('cos-german-prod').withdrawn
    assert use('grant', '--days', '90') == 0 and store.load('cos-german-prod').withdrawn       # never by running it again
    assert use('renew', '--days', '90') == 0
    now = store.load('cos-german-prod')
    assert not now.withdrawn and now.expires_at > first.expires_at + 88 * 86400 and now.rights == first.rights
    with pytest.raises(SystemExit):
        use('renew')
    said = capsys.readouterr().out
    assert 'portuguese' not in said.split('rights end', 1)[1] and said.count('renewed') == 2


def test_the_layer_gives_each_service_only_its_own_and_nothing_else_names_it():
    assert set(LAYER) == {'german', 'portuguese', 'portal', 'cos-scheduler', 'cos-agent-a'}
    assert all(m['bind'] == {'create_host_path': False} for s in LAYER for m in _mounts(s).values())
    assert _mounts('portal')['/run/partner-tutor']['read_only'] and _mounts('cos-scheduler')['/run/partner-tutor']['read_only']
    assert not _mounts('cos-agent-a')                                   # the agent never holds a key
    for path in ROOT.glob('docker-compose*.yml'):
        if path.name != 'docker-compose.partner-tutors.yml':
            assert not re.search('MINIMOI_(PARTNER_)?TUTOR_|COS_PARTNER_TUTOR', path.read_text()), path.name
    assert 'MC_PARTNER_TUTOR=${MC_PARTNER_TUTOR:-0}' in (ROOT / 'docker-compose.mc.prod.yml').read_text()
    listener = yaml.safe_load((ROOT / 'docker-compose.minimoi-1-2-production.yml').read_text())['services']['cos-scheduler']
    assert listener['environment']['COS_TOOL_LISTENER_PORT'] == '8771'


def test_once_on_it_survives_later_releases():
    for path in ('scripts/operations/deploy_scoped_release.sh', 'scripts/deploy.sh'):
        script = (ROOT / path).read_text()
        inclusion = 'if [[ -f "$PARTNER_TUTORS_LAYER" ]]; then\n  COMPOSE+=(-f "$PARTNER_TUTORS_LAYER")\nfi'
        assert script.count('PARTNER_TUTORS_LAYER=/opt/minimoi/docker-compose.partner-tutors.yml') == 1
        assert script.index('COMPOSE+=(-f "$MINIMOI_1_2_LAYER")') < script.index(inclusion) < script.index('"${COMPOSE[@]}" config -q')


def test_production_lets_master_craftsman_use_both_tutor_tools_on_the_owners_word():
    from core.mc_tools import policy
    rules = {}
    for name in ('prod', 'example'):
        raw = (ROOT / f'services/mc_operations/policy/mc-policy.{name}.json').read_bytes()
        doc = json.loads(raw)
        approval = json.dumps({'schema': policy.AUTHORITY_SCHEMA, 'revision': doc['revision'], 'digest': policy.digest_of(doc),
                               'approved_by': 'robert', 'approved_at': '2026-12-27T00:00:00Z', 'ref': '#1016'}).encode()
        made = policy.compile_policy(raw, approval)
        rules[name] = [(made.rule_for(t).tier, made.rule_for(t).capability, made.rule_for(t).egress) for t in ('minimoi_tutor_save', 'minimoi_tutor_read')]
    assert rules['prod'] == rules['example'] == [(2, 'tutor.save', 'none'), (1, 'tutor.read', 'none')]


node = pytest.mark.skipif(not shutil.which('node'), reason='node is not installed')


@node
@pytest.mark.parametrize('value,on', [(None, None), ('0', None), ('1', True)])
def test_chief_of_staffs_agent_gets_the_flag_only_when_named(tmp_path, value, on):
    script = (ROOT / 'docker/cos-agent-a/apply-config.sh').read_text()
    step = script[script.index('if [ "${COS_PARTNER_TUTOR'):script.index('if [ "${MINIMOI_DEPTH_PROOF')]
    config = tmp_path / 'openclaw.json'
    shutil.copy(ROOT / 'docker/cos-agent-a/openclaw.json', config)
    env = {k: v for k, v in os.environ.items() if k != 'COS_PARTNER_TUTOR'}
    subprocess.run(['sh', '-euc', f'dest="{config}"\n{step}'], check=True, env={**env, **({'COS_PARTNER_TUTOR': value} if value else {})})
    pinned, made = json.loads((ROOT / 'docker/cos-agent-a/openclaw.json').read_text()), json.loads(config.read_text())
    assert made['plugins']['entries']['cos-bound']['config'].pop('tutorEnabled', None) is on
    assert made == pinned


@node
@pytest.mark.parametrize('value,live,on', [(None, None, None), ('1', None, True), ('1', False, True), (None, True, False), ('0', True, False)])
def test_master_craftsmans_agent_is_switched_off_again_too(value, live, on):
    script = (ROOT / 'docker/mc-agent-container/start.sh').read_text()
    step = script[script.index('const tutors=process.env'):script.index('policy.refuseUnrecordedWorkshop(L);')]
    image = json.loads((ROOT / 'docker/mc-agent-container/openclaw.json').read_text())
    kept = {} if live is None else {'plugins': {'entries': {'minimoi-tools': {'config': {'tutorEnabled': live}}}}}
    code = f'const I={json.dumps(image)},L={json.dumps(kept)};{step}console.log(JSON.stringify(I))'
    env = {k: v for k, v in os.environ.items() if k != 'MC_PARTNER_TUTOR'}
    made = json.loads(subprocess.run(['node', '-e', code], check=True, capture_output=True, text=True,
                                     env={**env, **({'MC_PARTNER_TUTOR': value} if value else {})}).stdout)
    assert made['plugins']['entries']['minimoi-tools']['config'].pop('tutorEnabled', None) is on
    assert made == image
