"""Concrete registry constructor wiring; never invokes mount/Docker/provider IO."""
from pathlib import Path
import services
import pytest

ROOT=Path('/Users/vanstedum/Projects/personal-ai-agents/_working/init0024-foundation-dev')
if not (Path(services.__file__).parent/'agent_executor_linux').exists():services.__path__.append(str(ROOT/'services'))
from services.agent_executor_streams.__main__ import compose
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_linux.registry import FilesystemRegistry,ReadOnlyCheckoutMount

def test_compose_requires_concrete_readonly_mount_verifier(tmp_path,monkeypatch):
    values={}
    for name in ('ownership','registry','evidence','state'):
        path=tmp_path/name;path.mkdir(mode=0o700);values[name+'_directory']=str(path)
    values.update(docker_socket='/not-used/docker.sock',docker_api_version='1.44')
    # Native host test only replaces boot-id observation; all dependency
    # constructors are actual integrated classes, no fake registry/mount object.
    monkeypatch.setattr(LinuxCgroups,'_boot',lambda self:'synthetic-boot')
    server=compose(values)
    try:
        registry=server.service.authority.registry
        assert type(registry) is FilesystemRegistry
        assert type(registry.mounts) is ReadOnlyCheckoutMount
    finally:server.service.close()
