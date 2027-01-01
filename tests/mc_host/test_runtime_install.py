"""S1-H: the installer (scripts/mc_host/install_delegation_runner.sh, runtime_install.py and the systemd templates).

* Production's invocation is today's, byte for byte: the script as it stood before S1-H (``BEFORE``) and the script now
  are each run, unchanged, in a sandbox, and their plists, bundles, Keychain and launchctl calls and output compared.
  The sandbox's PATH holds only the tools the script uses, and ``security`` and ``launchctl`` are stand-ins that record
  their arguments (never a value) and change nothing: no Keychain item, LaunchAgent or network is touched.
* A version 2 install is rendered from a host.yaml template: the bundle with core/minimoi_actions and its digest, the
  interpreter pinned with its venv, host.yaml checked by the bundle's own rules, the launchd plist or the systemd
  units, and nothing loaded. Production's host configuration renders, and is never loaded by this build."""
import hashlib
import json
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.mc_delegation_runner import host as host_mod  # noqa: E402

BEFORE = "f2502d60"            # claude/harness-s1 at S1-H's start: install_delegation_runner.sh as production has it
SCRIPT = ROOT / "scripts" / "mc_host" / "install_delegation_runner.sh"
HELPER = ROOT / "scripts" / "mc_host" / "runtime_install.py"
TOOLS = ("git", "tar", "install", "cut", "tr", "shasum", "mkdir", "rm", "mv", "cat", "id", "dirname", "openssl",
         "head")
SECURITY = r'''#!/bin/bash
# security, in a sandbox: records each call with -w's value masked when one is given; a store of one file.
args=(); mask=0
for a in "$@"; do if [[ $mask == 1 ]]; then args+=("<value>"); mask=0; else args+=("$a"); fi
  if [[ "$a" == -w && "$1" == add-generic-password ]]; then mask=1; fi; done
echo "security ${args[*]}" >> "$SANDBOX_CALLS"
case "$1" in
  add-generic-password) : > "$SANDBOX_STORE" ;;
  delete-generic-password) rm -f "$SANDBOX_STORE" ;;
  find-generic-password)
    [[ -f "$SANDBOX_STORE" ]] || exit 44
    for a in "$@"; do [[ "$a" == -w ]] && printf 'sandbox-runner-token-0123456789abcdef0123456789abcdef\n'; done ;;
esac
exit 0
'''
LAUNCHCTL = '''#!/bin/bash
echo "launchctl $*" >> "$SANDBOX_CALLS"
exit 0
'''


def _git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _tree(root):
    """Every file under root with its SHA-256 (the bundle compared whole, not only its digest)."""
    out = {}
    for p in sorted(Path(root).rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _sandbox(tmp):
    """A repository whose origin/main holds the bundle's code, a PATH of the needed tools and the two stand-ins."""
    origin, repo, bin_ = tmp / "origin.git", tmp / "repo", tmp / "bin"
    bin_.mkdir()
    for name in TOOLS:
        found = shutil.which(name)
        if found is None:
            pytest.skip(f"{name} is not installed")
        (bin_ / name).symlink_to(found)
    (bin_ / "security").write_text(SECURITY)
    (bin_ / "launchctl").write_text(LAUNCHCTL)
    for n in ("security", "launchctl"):
        (bin_ / n).chmod(0o755)
    archive = _git("archive", "HEAD", "core/__init__.py", "core/canonical_json.py", "core/restore.py", "core/stop.py", "core/mc_delegation_runner",
                   "core/mc_delegation_dispatcher").stdout
    repo.mkdir()
    subprocess.run(["tar", "-x", "-C", str(repo)], input=archive, check=True)
    for args in (["init", "-q", "-b", "main"], ["-c", "user.email=t@x.test", "-c", "user.name=t", "add", "."],
                 ["-c", "user.email=t@x.test", "-c", "user.name=t", "commit", "-qm", "bundle"]):
        _git(*args, cwd=repo)
    _git("init", "-q", "--bare", str(origin))
    _git("remote", "add", "origin", str(origin), cwd=repo)
    _git("push", "-q", "origin", "main", cwd=repo)
    (repo / "scripts" / "mc_host").mkdir(parents=True)
    return repo, bin_


def _run_prod(tmp, repo, bin_, script_text, out):
    """The production invocation (no arguments), as Robert runs it, in the sandbox; its effects moved to ``out``."""
    home, calls, store = tmp / "home", tmp / "calls.log", tmp / "keychain"
    for p in (home, calls, store):
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
    (home / "Library" / "LaunchAgents").mkdir(parents=True)
    (home / "minimoi-runtime" / "runner-prod" / "mirrors" / "personal-ai-agents.git").mkdir(parents=True)  # no clone
    script = repo / "scripts" / "mc_host" / "install_delegation_runner.sh"
    script.write_text(script_text)
    env = {"HOME": str(home), "PATH": str(bin_), "SANDBOX_CALLS": str(calls), "SANDBOX_STORE": str(store),
           "LANG": "C"}
    for name in ("launchctl", "security"):            # the stand-ins, or nothing runs at all
        found = subprocess.run(["/bin/bash", "-c", f"command -v {name}"], env=env, capture_output=True, text=True)
        assert found.stdout.strip() == str(bin_ / name), found
    proc = subprocess.run(["/bin/bash", str(script)], env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    shutil.move(str(home), str(out / "home"))
    shutil.move(str(calls), str(out / "calls.log"))
    (out / "stdout").write_text(proc.stdout)
    return out


def test_productions_invocation_differs_from_before_only_by_the_build_arguments(tmp_path):
    try:
        before = _git("show", f"{BEFORE}:scripts/mc_host/install_delegation_runner.sh").stdout.decode()
    except subprocess.CalledProcessError:
        pytest.skip(f"{BEFORE} is not in this clone")
    now = SCRIPT.read_text()
    assert before != now                                             # the script did change (the version 2 path)
    repo, bin_ = _sandbox(tmp_path)
    runs = {}
    for name, text in (("before", before), ("now", now)):
        out = tmp_path / name
        out.mkdir()
        runs[name] = _run_prod(tmp_path, repo, bin_, text, out)
    label = "ai.minimoi.delegation-runner.prod"
    plists = {k: (v / "home" / "Library" / "LaunchAgents" / f"{label}.plist").read_bytes() for k, v in runs.items()}
    # #693 (27 Nov 2026): production's runner now also takes builds. The plist differs in exactly these argument
    # lines and nothing else; the Keychain calls and the output stay byte for byte.
    old, new = (set(plists[k].decode().splitlines()) for k in ("before", "now"))
    assert {line.strip() for line in old - new} == {
        "<string>--max-cost-usd</string><string>2</string><string>--scopes</string><string>research</string>"}
    assert {line.strip() for line in new - old} - {""} == {
        "<string>--max-cost-usd</string><string>10</string><string>--scopes</string><string>research,build</string>",
        "<string>--publish-repo</string><string>robertvanstedum/personal-ai-agents</string>",
        "<string>--publish-credential</string><string>gh</string>"}
    bundles = {k: _tree(v / "home" / "minimoi-runtime" / "runner-prod" / "bundle") for k, v in runs.items()}
    # INIT-0024 (7 Dec 2026): the dispatcher package imports core/canonical_json.py, so the bundle holds it.
    # INIT-2026-0038 (30 and 31 Dec 2026): it also imports core/stop.py and core/restore.py. These three, and nothing else, more.
    assert set(bundles["now"]) - set(bundles["before"]) == {"core/canonical_json.py", "core/restore.py", "core/stop.py"}
    assert bundles["before"].items() <= bundles["now"].items() and "run_runner.py" in bundles["now"]
    assert not any(p.startswith("core/minimoi_actions") for p in bundles["now"])
    calls = {k: (v / "calls.log").read_text() for k, v in runs.items()}
    assert calls["before"] == calls["now"]
    assert "launchctl bootstrap gui/" in calls["now"] and "<value>" in calls["now"]   # values never recorded
    out_before, out_now = ((runs[k] / "stdout").read_text().splitlines() for k in ("before", "now"))
    added = [line for line in out_now if line not in out_before]
    assert [line for line in out_now if line in out_before] == out_before
    assert len(added) == 1 and added[0].startswith("publish credential: gh ")          # names the source, no secret
    digests = {"now": host_mod.tree_digest(runs["now"] / "home" / "minimoi-runtime" / "runner-prod" / "bundle")[0]}
    print("prod-identity:", json.dumps({"plist_sha256": hashlib.sha256(plists["now"]).hexdigest(),
                                        "bundle_digest": digests["now"], "files": len(bundles["now"]),
                                        "calls": calls["now"].count("\n")}))


# ── version 2 renders ───────────────────────────────────────────────────────────────────────────────────────────
def _template(tmp, **over):
    values = json.loads((ROOT / "tests" / "mc_delegation_dispatcher" / "authority.test_values.json").read_text())
    (tmp / "authority.json").write_text(json.dumps(values))
    (tmp / "dev.dsn").write_text("dbname=never_used")
    os.chmod(tmp / "dev.dsn", 0o600)
    doc = {"schema": "minimoi.host.v1", "host_id": "mac-test-1", "environment": "dev", "principal": "robert",
           "roles": ["authority", "worker", "witness"], "expected_availability": "intermittent",
           "unreachable_grace_s": 900, "service_manager": "launchd",
           "authority": {"endpoint_id": "dev-authority", "dsn_file": str(tmp / "dev.dsn"),
                         "values": str(tmp / "authority.json")},
           "capabilities": ["repo:personal-ai-agents", "scope:build", "actor:fakework", "host:mac-local"],
           "concurrency": 1, "artifact_root": str(tmp / "home" / "artifacts"), "workspace_root": str(tmp / "home" / "w"),
           "mirrors": {"personal-ai-agents": str(tmp / "mirror.git")}, "stop_timeout_s": 20, **over}
    path = tmp / "host.template.yaml"
    path.write_text(json.dumps(doc))
    return path


def _render(tmp, template, *extra):
    proc = subprocess.run(["/bin/bash", str(SCRIPT), "--host-config", str(template), "--python", sys.executable,
                           "--ref", "HEAD", "--base", str(tmp / "base"), "--home", str(tmp / "home"), *extra],
                          capture_output=True, text=True, timeout=180, env={**os.environ,
                                                                             "MINIMOI_INSTALL_PYTHON": sys.executable})
    return proc


def test_gate_m_renders_the_bundle_the_pin_and_the_plist_and_loads_nothing(tmp_path):
    proc = _render(tmp_path, _template(tmp_path), "--path-prefix", str(tmp_path / "tripwire"))
    assert proc.returncode == 0, proc.stderr
    assert "NOT loaded" in proc.stdout
    base = tmp_path / "base"
    record = json.loads((base / "install.json").read_text())
    bundle = base / "bundle"
    assert (bundle / "core" / "minimoi_actions" / "grants.py").is_file() and (bundle / "run_runner.py").is_file()
    assert record["bundle_digest"] == host_mod.tree_digest(bundle)[0]           # P0's method, the bundle's own code
    assert record["commit"] == _git("rev-parse", "HEAD").stdout.decode().strip() and record["loaded"] is False
    installed = host_mod.load(base / "host.yaml")
    assert installed.bundle_root == bundle and installed.interpreter.prefix == Path(sys.prefix)
    assert installed.interpreter.packages == record["interpreter"]["packages"]
    plist = plistlib.loads((base / "service" / "ai.minimoi.runtime.dev.plist").read_bytes())
    assert plist["Label"] == "ai.minimoi.runtime.dev" and plist["KeepAlive"] is True and plist["ThrottleInterval"] == 30
    assert plist["ProgramArguments"] == [sys.executable, "-I", str(bundle / "run_runner.py"), "run", "--host-config",
                                         str(base / "host.yaml")]
    assert plist["ExitTimeOut"] > installed.stop_timeout_s                       # G4 finishes before launchd kills
    assert plist["EnvironmentVariables"]["HOME"] == str(tmp_path / "home")
    assert plist["EnvironmentVariables"]["PATH"].split(":")[0] == str(tmp_path / "tripwire")
    assert plist["StandardErrorPath"] == plist["StandardOutPath"]                 # stderr kept
    assert not (tmp_path / "home" / "Library").exists()


def test_a_staging_host_with_a_door_gets_both_units_in_upgrade_order(tmp_path):
    door = {"listen": "0.0.0.0:8443", "tls_cert": "/etc/minimoi/tls/fullchain.pem",
            "tls_key": "/etc/minimoi/tls/privkey.pem", "dsn_file": str(tmp_path / "dev.dsn"),
            "credentials": "/etc/minimoi/door-credentials.json"}
    template = _template(tmp_path, host_id="staging-1", expected_availability="always_on", unreachable_grace_s=600,
                         service_manager="systemd", door=door,
                         capabilities=["repo:personal-ai-agents", "scope:build", "actor:fakework", "host:always-on"])
    proc = _render(tmp_path, template, "--user", "minimoi")
    assert proc.returncode == 0, proc.stderr
    units = tmp_path / "base" / "service"
    rt = (units / "minimoi-runtime-dev.service").read_text()
    au = (units / "minimoi-authority-dev.service").read_text()
    bundle = tmp_path / "base" / "bundle"
    assert f"ExecStart={sys.executable} -I {bundle}/run_runner.py run --host-config" in rt
    assert f"ExecStart={sys.executable} -I {bundle}/run_runner.py authority --host-config" in au
    for text in (rt, au):
        assert "KillMode=mixed" in text and "Restart=always" in text and "User=minimoi" in text
        assert "TimeoutStopSec=30" in text and "@" not in text.replace("multi-user", "")
        assert "TOKEN" not in text and "PASSWORD" not in text
    assert "After=network-online.target minimoi-authority-dev.service" in rt          # the authority first
    assert "NOT installed" in proc.stdout and "systemctl" in proc.stdout


def test_productions_host_configuration_renders_and_is_never_loaded_by_this_build(tmp_path):
    template = _template(tmp_path, host_id="prod-ec2-1", environment="prod", expected_availability="always_on",
                         unreachable_grace_s=1800, roles=["worker"],
                         authority={"endpoint_id": "prod-authority", "url": "https://minimoi.ai/internal/mc/v1/"
                                    "delegation-runner", "credential_ref": "keychain:minimoi_runtime/prod",
                                    "values": str(tmp_path / "authority.json")})
    prod_values = json.loads((tmp_path / "authority.json").read_text())
    prod_values.update(environment="prod", routes={}, judgment=None)
    prod_values.pop("judgment")
    (tmp_path / "authority.json").write_text(json.dumps(prod_values))
    proc = _render(tmp_path, template)
    assert proc.returncode == 0, proc.stderr
    plist = plistlib.loads((tmp_path / "base" / "service" / "ai.minimoi.runtime.prod.plist").read_bytes())
    assert plist["Label"] == "ai.minimoi.runtime.prod"                           # never the version 1 runner's label
    refused = _render(tmp_path, template, "--load")
    assert refused.returncode != 0 and "load_prod_not_in_this_build" in refused.stderr
    refused = _render(tmp_path, template, "--label", "ai.minimoi.delegation-runner.prod")
    assert refused.returncode != 0 and "label_invalid" in refused.stderr


def test_a_template_the_bundle_refuses_installs_nothing_further(tmp_path):
    proc = _render(tmp_path, _template(tmp_path, concurrency=2))
    assert proc.returncode != 0 and "host_concurrency_unsupported" in proc.stderr
    assert not (tmp_path / "base" / "host.yaml").exists() and not (tmp_path / "base" / "service").exists()


def test_production_runner_folder_is_never_a_base(tmp_path):
    """S1-H review N6: --base ~/minimoi-runtime/runner-prod would have rebuilt production's live version 1 bundle in
    place. A base that is production's runner folder, holds it, or lies inside it, or that holds the bundle
    production's LaunchAgent runs, is refused before anything is written. All under a sandbox HOME here."""
    home = tmp_path / "home"
    prod = home / "minimoi-runtime" / "runner-prod"
    (prod / "bundle").mkdir(parents=True)
    (prod / "bundle" / "run_runner.py").write_text("production's\n")
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "bundle").mkdir(parents=True)
    (elsewhere / "bundle" / "run_runner.py").write_text("production's, moved\n")
    agents = home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "ai.minimoi.delegation-runner.prod.plist").write_bytes(plistlib.dumps(
        {"Label": "ai.minimoi.delegation-runner.prod",
         "ProgramArguments": ["/usr/bin/python3", "-I", str(elsewhere / "bundle" / "run_runner.py"), "--door", "x"]}))
    template = _template(tmp_path)
    for base in (prod, home / "minimoi-runtime", prod / "bundle", elsewhere):
        proc = subprocess.run(["/bin/bash", str(SCRIPT), "--host-config", str(template), "--python", sys.executable,
                               "--ref", "HEAD", "--base", str(base), "--home", str(tmp_path / "rt-home")],
                              capture_output=True, text=True, timeout=180,
                              env={**os.environ, "HOME": str(home), "MINIMOI_INSTALL_PYTHON": sys.executable})
        assert proc.returncode != 0 and "base_holds_production" in proc.stderr, (base, proc.stdout, proc.stderr)
    assert (prod / "bundle" / "run_runner.py").read_text() == "production's\n"           # untouched
    assert (elsewhere / "bundle" / "run_runner.py").read_text() == "production's, moved\n"
    assert sorted(p.name for p in prod.iterdir()) == ["bundle"] and not (home / "minimoi-runtime" / "bundle").exists()
    proc = _render(tmp_path, template)                                  # any other base still renders
    assert proc.returncode == 0, proc.stderr


def test_p1a_production_mac_worker_renders_from_its_template_beside_the_version_1_runner(tmp_path):
    """P1-a item 5: S1-H's installer, its prod invocation with the real host.mac-prod-1.json, prepared and rendered
    only: the bundle, the pin, host.yaml checked by the bundle's own rules and the authority's v2 file, and the plist
    ai.minimoi.runtime.prod. Nothing is loaded (--load is refused for prod), and the version 1 runner's label and
    folder are never touched (it stays beside the new worker until Robert retires it)."""
    template = json.loads((ROOT / "scripts" / "mc_host" / "host.mac-prod-1.json").read_text())
    base = tmp_path / "base"
    template["authority"]["values"] = str(base / "bundle" / "core" / "mc_delegation_dispatcher" / "authority.prod.json")
    for key in ("artifact_root", "workspace_root"):
        template[key] = str(tmp_path / "home" / key)
    template["mirrors"] = {"personal-ai-agents": str(tmp_path / "mirror.git")}
    template["effect_sink"]["path"] = str(tmp_path / "home" / "acceptance" / "effects.jsonl")
    path = tmp_path / "host.mac-prod-1.json"
    path.write_text(json.dumps(template))
    proc = _render(tmp_path, path)
    assert proc.returncode == 0, proc.stderr
    assert "NOT loaded" in proc.stdout
    record = json.loads((base / "install.json").read_text())
    assert (record["environment"], record["host_id"], record["runner_id"], record["authority_transport"],
            record["label"], record["loaded"]) == ("prod", "mac-prod-1", "mac-prod-1:runner", "door",
                                                    "ai.minimoi.runtime.prod", False)
    installed = host_mod.load(base / "host.yaml")
    assert installed.test_routes_in_production and installed.notifier.kind == "telegram"
    assert installed.witness_read.credential_ref.startswith("keychain:")
    plist = plistlib.loads((base / "service" / "ai.minimoi.runtime.prod.plist").read_bytes())
    assert plist["Label"] == "ai.minimoi.runtime.prod" and plist["ProgramArguments"][-2:] == ["--host-config",
                                                                                              str(base / "host.yaml")]
    text = (base / "host.yaml").read_text() + (base / "service" / "ai.minimoi.runtime.prod.plist").read_text()
    assert "TOKEN" not in text.upper().replace("TOKEN_REF", "").replace("BOT_TOKEN", "")    # references only
    refused = _render(tmp_path, path, "--load")
    assert refused.returncode != 0 and "load_prod_not_in_this_build" in refused.stderr
    assert not (tmp_path / "home" / "Library").exists()


# ── dev switch-on F1: a launcher is never what gets pinned ──────────────────────────────────────────────────────
def _shim(tmp, target=None):
    """A launcher like the Mac's /usr/bin/python3 (the Command Line Tools shim): a different file that execs the real
    interpreter, so the running process's sys.executable is the real one, never the shim's own path."""
    shim = tmp / "shim-bin" / "python3"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text(f'#!/bin/sh\nexec "{target or sys.executable}" "$@"\n')
    shim.chmod(0o755)
    return shim


def _render_with(tmp, template, python, *extra):
    return subprocess.run(["/bin/bash", str(SCRIPT), "--host-config", str(template), "--python", str(python),
                           "--ref", "HEAD", "--base", str(tmp / "base"), "--home", str(tmp / "home"), *extra],
                          capture_output=True, text=True, timeout=180,
                          env={**os.environ, "MINIMOI_INSTALL_PYTHON": sys.executable})


def test_the_runtimes_pin_check_refuses_a_shim_path(tmp_path):
    """The defect as dev found it: a pin naming the launcher fails the runtime's own check while the real
    interpreter runs (host.interpreter_problems compares real paths)."""
    shim = _shim(tmp_path)
    real = subprocess.run([str(shim), "-I", "-c", "import sys; print(sys.executable)"], capture_output=True,
                          text=True, check=True).stdout.strip()
    assert os.path.realpath(real) != os.path.realpath(shim)                     # the shim is not the interpreter
    doc = json.loads(_template(tmp_path).read_text())
    for path, problems in ((shim, ["interpreter_unpinned"]), (real, [])):
        cfg = host_mod.parse({**doc, "interpreter": {"path": str(path), "version": "%d.%d" % sys.version_info[:2]},
                              "bundle_root": str(ROOT)})
        assert host_mod.interpreter_problems(cfg, executable=real) == problems, path


def test_a_shim_python_is_resolved_and_the_pinned_path_passes_doctor(tmp_path):
    """F1: --python names a launcher. The installer pins the interpreter the launcher runs (host.yaml and the
    plist), says so, and the runtime's own doctor under that pin is ok (interpreter pinned = running)."""
    shim = _shim(tmp_path)
    proc = _render_with(tmp_path, _template(tmp_path), shim)
    assert proc.returncode == 0, proc.stderr
    base = tmp_path / "base"
    real = sys.executable                                    # what the shim runs (a venv's python keeps its venv)
    record = json.loads((base / "install.json").read_text())
    assert record["interpreter"]["path"] == real and record["interpreter_requested"] == str(shim)
    assert f"note: --python {shim} runs {real}" in proc.stderr
    installed = host_mod.load(base / "host.yaml")
    assert str(installed.interpreter.path) == real
    plist = plistlib.loads((base / "service" / "ai.minimoi.runtime.dev.plist").read_bytes())
    assert plist["ProgramArguments"][0] == real                                  # launchd runs the pinned file
    doctor = subprocess.run([real, "-I", str(base / "bundle" / "run_runner.py"), "doctor", "--host-config",
                             str(base / "host.yaml")], capture_output=True, text=True, timeout=120)
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert "interpreter_unpinned" not in doctor.stdout


def test_a_real_or_venv_interpreter_is_pinned_as_given(tmp_path):
    """No launcher: the given path is kept (a venv's bin/python stays the pin, so the venv stays the prefix)."""
    proc = _render(tmp_path, _template(tmp_path))
    assert proc.returncode == 0, proc.stderr
    record = json.loads((tmp_path / "base" / "install.json").read_text())
    assert record["interpreter"]["path"] == sys.executable and "note: --python" not in proc.stderr


def test_an_interpreter_that_cannot_be_resolved_is_refused_before_anything_is_written(tmp_path):
    liar = tmp_path / "liar" / "python3"
    liar.parent.mkdir()
    liar.write_text('#!/bin/sh\necho \'{"executable": "python3"}\'\n')         # not an absolute path
    liar.chmod(0o755)
    proc = _render_with(tmp_path, _template(tmp_path), liar)
    assert proc.returncode != 0 and "interpreter_unresolvable" in proc.stderr
    assert not (tmp_path / "base").exists()


def test_the_macs_own_usr_bin_python3_renders_the_production_worker_pinned_to_the_real_interpreter(tmp_path):
    """F1 on the real thing, where the Mac has it: production's runbook command with ``--python /usr/bin/python3``
    (the Command Line Tools shim). The pin, host.yaml and the plist name the interpreter the shim runs, and the
    runtime's own pin check (run by the installer under that pin) passes. Skipped where /usr/bin/python3 is not a
    launcher."""
    usr = Path("/usr/bin/python3")
    if not usr.exists():
        pytest.skip("no /usr/bin/python3")
    probe = subprocess.run([str(usr), "-I", "-c", "import sys; print(sys.executable)"], capture_output=True, text=True,
                           timeout=60)
    if probe.returncode != 0 or os.path.realpath(probe.stdout.strip()) == os.path.realpath(usr):
        pytest.skip("/usr/bin/python3 is not a launcher here")
    real = probe.stdout.strip()
    template = json.loads((ROOT / "scripts" / "mc_host" / "host.mac-prod-1.json").read_text())
    base = tmp_path / "base"
    template["authority"]["values"] = str(base / "bundle" / "core" / "mc_delegation_dispatcher" / "authority.prod.json")
    for key in ("artifact_root", "workspace_root"):
        template[key] = str(tmp_path / "home" / key)
    template["mirrors"] = {"personal-ai-agents": str(tmp_path / "mirror.git")}
    template["effect_sink"]["path"] = str(tmp_path / "home" / "acceptance" / "effects.jsonl")
    path = tmp_path / "host.mac-prod-1.json"
    path.write_text(json.dumps(template))
    proc = _render_with(tmp_path, path, usr)
    assert proc.returncode == 0, proc.stderr
    record = json.loads((base / "install.json").read_text())
    assert record["interpreter"]["path"] == real != str(usr) and record["interpreter_requested"] == str(usr)
    assert str(host_mod.load(base / "host.yaml").interpreter.path) == real
    plist = plistlib.loads((base / "service" / "ai.minimoi.runtime.prod.plist").read_bytes())
    assert plist["ProgramArguments"][0] == real
    print("f1-mac:", json.dumps({"requested": str(usr), "pinned": real, "version": record["interpreter"]["version"]}))
