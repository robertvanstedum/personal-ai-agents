#!/usr/bin/env python3
"""The 1.4 and 1.5 trial beside the daily staging services. Made-up data only.

    run_trial.py --source <checkout> --work <new empty folder> [--build]

It builds the four real images and a test driver from <checkout>, then runs
tests/test_partner_tutor_end_to_end.py with each service in its own image.
The driver and the services share one network that leads nowhere, so they reach
each other and nothing else: no daily service, no database, no provider.
Every container has a fixed trial name. Only those names are ever stopped, and
a name already in use stops the trial before it starts. Standard library only.
"""
import argparse
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

LOCK = "/opt/minimoi-staging/uat/.uat.lock"
IMAGES = dict(german="german", portuguese="portuguese", cos="cos-scheduler", mc="portal")
ROLES = dict(german="tutor_process", portuguese="tutor_process", cos="cos_process", mc="mc_process")
PREFIX = "minimoi-trial-1415-"
LIMITS = ["--memory", "700m", "--pids-limit", "256", "--security-opt", "no-new-privileges"]
RUN = "import json,sys;import partner_tutor_processes as t;t.isolate();getattr(t,sys.argv[1])(json.loads(sys.argv[2]))"


def docker(*args, check=True, **options):
    return subprocess.run(["docker", *args], check=check, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          universal_newlines=True, **options)


def build(source, tag):
    for image in sorted(set(IMAGES.values())):
        print("building", image, flush=True)
        done = docker("build", "-q", "-f", f"{source}/docker/Dockerfile.{image}", "-t", f"minimoi-trial/{image}:{tag}",
                      source, check=False)
        if done.returncode:
            sys.exit(done.stdout[-3000:])
    print("building driver", flush=True)
    here = str(Path(__file__).resolve().parent)
    done = docker("build", "-q", "-f", here + "/Dockerfile.driver", "--build-arg", f"PORTAL=minimoi-trial/portal:{tag}",
                  "-t", f"minimoi-trial/driver:{tag}", here, check=False)
    if done.returncode:
        sys.exit(done.stdout[-3000:])


class Host:
    """Answers the driver. It starts nothing but the four services, and mounts nothing outside the work folder."""

    def __init__(self, work, tag, tests):
        self.work, self.tag, self.tests = work, tag, tests
        self.logs = []

    def inside(self, path):
        """The driver's /trial/... or /tmp/... as the folder on this host."""
        for seen, real in (("/trial/", self.work), ("/tmp/", self.work / "tmp")):
            if path.startswith(seen):
                found = (real / path[len(seen):]).resolve()
                if self.work in found.parents:
                    return str(found)
        raise ValueError("path outside the trial")

    def answer(self, asked):
        name, action = asked["name"], asked["action"]
        if name not in IMAGES:
            raise ValueError("unknown service")
        box = PREFIX + name
        if action == "running":
            return dict(running=docker("inspect", "-f", "{{.State.Running}}", box, check=False).stdout.strip() == "true")
        if action in ("pause", "unpause"):
            # A service that is not paused needs no waking. The test wakes all of them before it stops them.
            docker(action, box, check=action == "pause")
            return {}
        if action == "stop":
            docker("rm", "-f", box, check=False)
            return {}
        if action != "start" or asked["role"] != ROLES[name]:
            raise ValueError("unknown request")
        docker("rm", "-f", box, check=False)
        mounts = []
        for folder in [*asked["folders"], asked["database"]]:
            mounts += ["-v", f"{self.inside(folder)}:{folder}"]
        values = []
        for key, value in asked["environ"].items():
            values += ["-e", f"{key}={value}"]
        docker("run", "-d", "--name", box, "--network", f"container:{PREFIX}driver", *LIMITS, *mounts, *values,
               "-v", f"{self.tests}:/app/trial_tests:ro", f"minimoi-trial/{IMAGES[name]}:{self.tag}",
               "python", "-c", RUN, asked["role"], json.dumps(asked["cfg"]))
        log = open(self.inside(asked["log"]), "a")
        self.logs.append(subprocess.Popen(["docker", "logs", "-f", box], stdout=log, stderr=subprocess.STDOUT))
        return {}

    def serve(self, over):
        control = self.work / "control"
        while not over.is_set():
            for request in sorted(control.glob("*.ask")):
                try:
                    said = dict(ok=True, **self.answer(json.loads(request.read_text())))
                except Exception as error:
                    why = error.stdout[-600:] if isinstance(error, subprocess.CalledProcessError) else str(error)
                    said = dict(ok=False, why=why)
                draft = request.with_suffix(".reply")
                draft.write_text(json.dumps(said))
                request.unlink()
                draft.rename(request.with_suffix(".answer"))
            time.sleep(0.02)


def switched_off(tag):
    """Each image's own start command, with no new setting. This is what a release with the parts off starts.

    The portal says 405 for any unknown address it is sent data at. A route that exists refuses an unsigned call otherwise.
    """
    plain = dict(german=8767, portuguese=8770, cos=8769, mc=5001)
    fine = True
    for name, port in plain.items():
        route = 'sources' if name in ('cos', 'mc') else 'tutor/stops'
        language = 'german' if name in ('cos', 'mc') else name
        box = PREFIX + "off"
        docker("run", "-d", "--name", box, "--network", "none", *LIMITS, "-e", "FLASK_SECRET=synthetic",
               "-e", "MINIMOI_ROLE=standby", "-e", "PORTAL_SECRET_KEY=" + "made-up-" * 8,
               "-e", "DATABASE_URL=postgresql://nobody@127.0.0.1:1/none", f"minimoi-trial/{IMAGES[name]}:{tag}")
        try:
            probe = ("import urllib.request as u,urllib.error as e\n"
                     f"print(u.urlopen('http://127.0.0.1:{port}/health',timeout=5).status)\n"
                     "try: print(u.urlopen(u.Request('http://127.0.0.1:%d/internal/domain-api/v1/%s/%s',"
                     "data=b'{}',method='POST'),timeout=5).status)\nexcept e.HTTPError as x: print(x.code)" % (port, language, route))
            if name in ("german", "portuguese"):
                probe += ("\ntry: print(u.urlopen('http://127.0.0.1:%d/partner-saves',timeout=5).status)"
                          "\nexcept e.HTTPError as x: print(x.code)" % port)
            for _ in range(30):
                time.sleep(1)
                said = docker("exec", box, "python", "-c", probe, check=False)
                if said.returncode == 0:
                    break
            expected = [["200", "404", "404"]] if name in ("german", "portuguese") else [["200", "404"], ["200", "405"]]
            good = said.returncode == 0 and said.stdout.split() in expected
            print(f"switched off, {name}: {'healthy, no tutor route' if good else 'FAILED ' + said.stdout[-400:] + docker('logs', '--tail', '15', box, check=False).stdout}")
            fine &= good
        finally:
            docker("rm", "-f", box, check=False)
    return fine


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--tag", required=True, help="the commit, used as the image tag")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--lock", default=LOCK)
    parser.add_argument("-k", default="")
    parser.add_argument("--environment", default="staging", choices=("staging", "prod"), help="what the made-up services are told they are")
    args = parser.parse_args()
    source, work = Path(args.source).resolve(), Path(args.work).resolve()
    with open(args.lock, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("another lane is using staging")
        if docker("ps", "-aq", "--filter", "name=" + PREFIX).stdout.strip():
            sys.exit("a trial container is already there")
        work.mkdir(mode=0o700)          # must be new, so nothing older is ever mounted or overwritten
        for part in ("control", "tmp", "run"):
            (work / part).mkdir(mode=0o700)
        (work / "tmp").chmod(0o1777)
        if args.build:
            build(str(source), args.tag)
        fine = switched_off(args.tag)
        tests, kit = source / "tests", Path(__file__).resolve().parent
        over = threading.Event()
        host = Host(work, args.tag, tests)
        serving = threading.Thread(target=host.serve, args=(over,))
        serving.start()
        try:
            driver = docker(
                "run", "--name", PREFIX + "driver", "--network", "none", "--memory", "1200m",
                "-v", f"{work}:/trial", "-v", f"{work}/tmp:/tmp", "-v", f"{tests}:/app/tests:ro",
                "-v", f"{kit}:/kit:ro", "-e", "PYTHONPATH=/app:/kit", "-e", "MM15_TEST_POSTGRES=1",
                "-e", "MM15_TEST_HTTP=1", "-e", "DISABLE_TELEGRAM_POLL=1", "-e", "MINIMOI_ROLE=standby",
                "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PARTNER_TUTOR_TEST_ENV=" + args.environment, f"minimoi-trial/driver:{args.tag}",
                "python", "-m", "pytest", "-p", "containers", "-p", "no:cacheprovider", "--basetemp=/trial/run/pytest",
                "-q", "-rA", "--tb=short", "tests/test_partner_tutor_end_to_end.py", *(["-k", args.k] if args.k else []),
                check=False)
        finally:
            for name in (*IMAGES, "driver", "off"):
                docker("rm", "-f", PREFIX + name, check=False)
            over.set()
            serving.join(60)
            for one in host.logs:
                one.wait(20)
    (work / "result.txt").write_text(driver.stdout)
    print(driver.stdout[-6000:])
    left = docker("ps", "-aq", "--filter", "name=" + PREFIX).stdout.strip()
    print("trial containers left:", len(left.split()))
    sys.exit(0 if fine and driver.returncode == 0 and not left else 1)


if __name__ == "__main__":
    main()
