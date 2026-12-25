import json,os,subprocess
from pathlib import Path
import pytest

ROOT=Path('/tmp/minimoi-fixture-root')
HERE=Path(__file__).resolve().parent
OUT='/minimoi/cos/outbox'
STORE='/var/lib/minimoi/turn-output-store'


def render(tmp,isolated):
    env={name:'fixture' for name in ('MINIMOI_MODEL_GATEWAY_KEY','XAI_API_KEY','ANTHROPIC_API_KEY',
        'OPENAI_API_KEY','MINIMOI_MODEL_GATEWAY_RECEIPT_KEY','COS_AGENT_A_GATEWAY_TOKEN')}
    env.update(PATH=os.environ['PATH'],HOME=os.environ['HOME'],MINIMOI_ROOT=str(ROOT),
               COMPOSE_DISABLE_ENV_FILE='1',MINIMOI_IMAGE_TAG='trial')
    args=['docker','compose','-p','trial','--profile','bots']
    for name in ('docker-compose.prod.yml','docker-compose.staging.yml'):
        path=tmp/name
        path.write_bytes(subprocess.check_output(['git','-C',os.environ['PINNED'],'show','183f60376:'+name]))
        args+=['-f',str(path)]
    if isolated:
        args+=['-f',str(HERE/'isolated.yml')]
    result=subprocess.run(args+['config','--no-env-resolution','--format','json'],env=env,
                          cwd=tmp,capture_output=True,timeout=20)
    assert result.returncode==0,result.stderr.decode()[-600:]
    return json.loads(result.stdout)


@pytest.fixture(scope='module')
def layouts(tmp_path_factory):
    tmp=tmp_path_factory.mktemp('render')
    return render(tmp,False),render(tmp,True)


def mounts(config,service):
    return {v['target']:v for v in config['services'][service]['volumes']}


def test_reproduce_shared_write(layouts):
    source=mounts(layouts[0],'cos-agent-a')[OUT]
    assert source['source']==str(ROOT/'cos/outbox') and not source.get('read_only')


def test_native_commands_have_no_shared_output_mount(layouts):
    current=mounts(layouts[1],'cos-agent-a')
    assert current[OUT]['type']=='tmpfs' and current[OUT]['read_only'] is True
    assert STORE not in current
    for v in current.values():
        if v['type']=='bind':
            for folder in [ROOT/'cos/outbox',ROOT/'cos/turn-output-store']:
                src=Path(v['source'])
                assert not folder.is_relative_to(src) and not src.is_relative_to(folder)


def test_storage_is_scheduler_only(layouts):
    services=layouts[1]['services']
    store=mounts(layouts[1],'cos-scheduler')[STORE]
    assert store['source']==str(ROOT/'cos/turn-output-store')
    assert store['bind']['create_host_path'] is False
    for name in services:
        if name=='cos-scheduler':
            continue
        for v in services[name].get('volumes',[]):
            if v['type']=='bind':
                src=Path(v['source'])
                assert not (ROOT/'cos/turn-output-store').is_relative_to(src),name


def test_only_two_mount_changes(layouts):
    import copy
    old,new=map(copy.deepcopy,layouts)
    for obj in (old,new):
        for name,target in [('cos-agent-a',OUT),('cos-scheduler',STORE)]:
            svc=obj['services'][name]
            svc['volumes']=[v for v in svc['volumes'] if v['target']!=target]
    assert old==new
