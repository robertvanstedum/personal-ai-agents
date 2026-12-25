"""Materialize the seven-file portal overlay without activating the other Dev routes."""
from pathlib import Path
import hashlib
import shutil
import subprocess
import sys

root = Path(__file__).resolve().parents[3]
output = Path(sys.argv[1]).resolve()
output.mkdir(mode=0o700, parents=True, exist_ok=False)
portal = "minimoi_portal/"
base = "654f5e5d4f82b2c756cfdd24a0491c50be6b8291"
names = ["app.py","handoff_exhibit.py","review_example.json","templates/dashboard.html",
         "templates/handoff_exhibit.html","static/handoff.css","static/handoff.js"]
rows = []
for name in names:
    target = output / portal / name
    target.parent.mkdir(parents=True, exist_ok=True)
    data = (root / portal / name).read_bytes()
    if name == "app.py":
        original = subprocess.check_output(["git","show",base+":"+portal+name],cwd=root)
        start = data.index(b"from minimoi_portal import handoff_exhibit")
        boundary = "# ── Curator proxy".encode()
        data = (original[:original.index(b'@app.route("/dashboard")')] +
                data[start:data.index(boundary,start)] + original[original.index(boundary):])
    target.write_bytes(data)
    rows.append(hashlib.sha256(data).hexdigest() + "  " + portal + name)
(output/"files.sha256").write_text("\n".join(rows)+"\n")
for name in ("Dockerfile","release.py","probe.py","SPEC.md","browser.py","browser.sh"):
    shutil.copyfile(Path(__file__).with_name(name),output/name)
