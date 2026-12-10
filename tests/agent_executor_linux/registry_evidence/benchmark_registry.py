"""Actual retained repository tree timing; synthetic mount seam, NOT qualification."""
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from services.agent_executor_linux import registry as r

repo=Path(sys.argv[1]);output=Path(sys.argv[2]);start=time.monotonic()
commit=subprocess.check_output(['/usr/bin/git','-C',str(repo),'rev-parse','HEAD'],text=True).strip()
work=Path(tempfile.mkdtemp(prefix='init0024-registry-benchmark-',dir='/private/tmp'))
try:
    root=work/'registry';root.mkdir(mode=0o700);archive=work/'source.tar'
    subprocess.run(['/usr/bin/git','-C',str(repo),'archive','--format=tar','--output='+str(archive),commit],check=True,timeout=60)
    archive.chmod(0o600)
    expected=r.git_tree(repo,commit,deadline=time.monotonic()+20)
    omissions=tuple(p for p,e in expected.items() if e['symlink'])
    began=time.monotonic();checkout=r.install_checkout(root,repo,commit,archive,deadline=time.monotonic()+90,omit_symlinks=omissions)
    install_seconds=time.monotonic()-began
    tree=root/'checkouts'/checkout['archive_sha256'][7:]/'tree'
    manifest=json.loads((tree.parent/'manifest.json').read_text())
    mounts=r.ReadOnlyCheckoutMount()
    # Explicit synthetic seam ONLY measures actual retained metadata traversal.
    # This Mac cannot supply Linux readonly-mount or cgroup qualification.
    mounts.proof=lambda tree,deadline:{'mount_id':1,'device':'benchmark','root':'benchmark','point':str(tree),
        'filesystem':'synthetic','source':'synthetic','boot':'synthetic','tree_identity':r._identity(Path(tree).stat())}
    times=[]
    for _ in range(7):
        began=time.monotonic();r._verify_checkout(root,checkout,commit,time.monotonic()+2,mounts=mounts)
        times.append(time.monotonic()-began)
    result={'qualification':False,'mount_evidence':'synthetic timing seam; actual host readonly mount/cgroup qualification still required',
        'platform':sys.platform,'commit':commit,'tracked_entries':len(expected),'retained_files':len(manifest['files']),
        'retained_bytes':manifest['total_bytes'],'largest_file':max(f['bytes'] for f in manifest['files'].values()),
        'directories':len(manifest['directories']),'omitted_symlinks':list(omissions),'install_seconds':install_seconds,
        'metadata_seconds':times,'median_metadata_seconds':statistics.median(times),'max_metadata_seconds':max(times),
        'full_registry_resolve_measured':False,'total_seconds':time.monotonic()-start}
    output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
finally:
    for directory,_,files in os.walk(work):
        os.chmod(directory,0o700)
        for file in files:os.chmod(Path(directory)/file,0o600)
    shutil.rmtree(work)
