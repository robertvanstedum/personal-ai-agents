import os
from pathlib import Path
import subprocess
import threading
import pytest
from tests.partnership.test_planning_studio import setup,commit,git
from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_wait import PlanningWait, Request
from core.lead_wake.wake_driver import WakeDriver
from core.lead_wake.mirror_signal import MirrorSignal


@pytest.mark.parametrize('lead',['mc','cos'])
def test_real_mirror_change_and_authenticated_read(setup, tmp_path, lead):
    repo,svc,call,remote,checkout = setup
    iid = 'INIT-2026-0001'
    seed = tmp_path/'seed'
    (seed/'initiatives/INIT-2026-0001-existing/README.md').write_text('New design')
    commit(seed)
    sha = git(seed,'rev-parse','HEAD')
    # Precompute the requested revision from a disposable local Git tree.
    meta = git(seed,'rev-parse','HEAD:initiatives/INIT-2026-0001-existing/initiative.json')
    from core.canonical_json import digest
    path = 'initiatives/INIT-2026-0001-existing/README.md'
    tree = git(seed,'ls-tree','HEAD',path).split()[:3]
    revision = digest([meta,tree])
    req = Request(repo.principal,'synthetic',lead,'A','W','R',iid,'README.md',revision,sha)
    observed, ready = threading.Event(), threading.Event()
    def read(seat,args):
        doc = call(seat,'read',args).json
        if doc.get('repository_commit') != sha:
            observed.set()
        return doc
    wait = PlanningWait(Inbox(tmp_path/'wake.db',None),lambda r:r==req,read)
    def review(r):
        if wait.claim(r):
            ready.set()
    driver = WakeDriver(wait,repo.principal,'synthetic',lead,review)
    root = tmp_path/'mirror'
    signal = MirrorSignal(root/'tree',driver)
    driver.register(req)
    worker = threading.Thread(target=driver.run,daemon=True)
    worker.start()
    try:
        assert observed.wait(5)
        assert not signal.after_pass()
        assert not ready.is_set()
        git(seed,'push',str(remote),'HEAD:main')
        subprocess.run(['bash','scripts/operations/planning_mirror.sh','refresh'],check=True,
            env=dict(os.environ,MINIMOI_PLANNING_ROOT=str(root),MINIMOI_PLANNING_REMOTE=str(remote),MINIMOI_PLANNING_BRANCH='main'))
        assert signal.after_pass()
        assert not signal.after_pass()
        assert ready.wait(5), (revision, call(lead,'read',{'initiative_id':iid}).json.get('revision'))
    finally:
        driver.close()
        worker.join(6)
    assert not worker.is_alive()
