"""Carries out the merges the owner approved on a staging work thread (Spec 60 section 6), with his GitHub sign-in.

It asks staging's portal for one approved action, checks that the pull request is still exactly what was approved, asks
the portal once more immediately before acting, and merges with a request that names the destination branch and the exact
commit. A pull request re-pointed at another branch in the meantime therefore changes nothing about where the commit
goes. It never names main (that releases to production), never deletes a branch, and never tries again when it cannot
tell whether a merge happened.

Stdlib only. It keeps a note of each action before it acts, so a restart checks rather than repeats.
"""
import fcntl
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

URL = "https://dev.minimoi.ai/internal/supervision/v1/worker"          # staging only
REPOS = ("robertvanstedum/personal-ai-agents",)
NEVER_INTO = ("main", "master")
TARGET = re.compile(r"([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})#([1-9][0-9]{0,6})@([0-9a-f]{40})>"
                    r"([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})")
# GitHub received the request and said no. Anything else that goes wrong after sending leaves the outcome unknown.
STATUS = re.compile(r"HTTP/[0-9.]+ ([0-9]{3})\b")        # the first line `gh api -i` prints
REFUSED = (403, 404, 409, 422)
NO_RUN = str(uuid.UUID(int=0))      # says "nothing was started by me"; the record refuses it once anything has been
GRANT_GOOD_S = 30            # a go-ahead older than this (the Mac slept, say) is not acted on
POLL_S = 30
GH_S = 90
GH = os.environ.get("MINIMOI_GH") or "/opt/homebrew/bin/gh"


def gh(args):
    """(exit code, output, errors); exit code None when no answer came in time."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1", GH_HOST="github.com")
    try:
        done = subprocess.run([GH, *args], capture_output=True, text=True, timeout=GH_S, env=env,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", "no answer in time"
    return done.returncode, done.stdout, done.stderr


def _json(run, args):
    code, out, _ = run(args)
    if code != 0:
        return None
    try:
        found = json.loads(out)
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def look(run, repo, number):
    return _json(run, ["pr", "view", number, "--repo", repo, "--json", "state,isDraft,baseRefName,headRefOid"])


def first_line(text):
    line = next((x.strip() for x in (text or "").split("\n") if x.strip()), "")
    return re.sub(r"[^\x20-\x7e]", "", line)[:200]


def merged_as_approved(pr, sha, branch):
    return pr.get("state") == "MERGED" and pr.get("headRefOid") == sha and pr.get("baseRefName") == branch


def carry_out(target, start, run=gh):
    """(outcome, words). ``start`` asks the portal immediately before the one request that changes anything; when it
    answers no, the outcome is 'skipped' and nothing is sent."""
    found = TARGET.fullmatch(target or "")
    if not found:
        return "failed", "The action could not be read. Nothing was tried."
    repo, number, sha, branch = found.groups()
    if repo not in REPOS:
        return "failed", "This runner may not merge in that repository. Nothing was tried."
    if branch in NEVER_INTO or branch.startswith(("refs/", "heads/")):
        return "failed", "It would merge into main, which releases to production. Nothing was tried."
    home = _json(run, ["repo", "view", repo, "--json", "defaultBranchRef"])
    pr = look(run, repo, number)
    if pr is None or not home:
        return "failed", "The pull request could not be read. Nothing was tried."
    merged = merged_as_approved(pr, sha, branch)
    why = None if merged else (
        "It is not open." if pr.get("state") != "OPEN" else
        "It is still a draft." if pr.get("isDraft") else
        "It now points at a different branch than you approved." if pr.get("baseRefName") != branch else
        "It has changed since it was proposed." if pr.get("headRefOid") != sha else None)
    if branch == (home.get("defaultBranchRef") or {}).get("name"):
        why = "That is the repository's main branch."
    if why:
        return "failed", why + " Nothing was tried."
    granted = start()
    if granted == "unconfirmed":
        return "held", "The go-ahead could not be confirmed, so nothing was sent from here. Check the pull request."
    if not granted:
        return "skipped", "The approval no longer stands. Nothing was tried."
    if merged:
        return "done", "It was already merged."
    code, out, err = run(["api", "-i", "--method", "POST", f"repos/{repo}/merges", "-f", f"base={branch}",
                          "-f", f"head={sha}",
                          "-f", f"commit_message=Merge pull request #{number} (approved on a work thread)"])
    found = STATUS.match(out or "")
    status = int(found[1]) if found else None
    if code == 0 and status in (201, 204):
        return "done", "Merged."
    if code is not None and status in REFUSED:
        return "failed", "GitHub refused it: " + first_line(err)
    return "held", "The merge was sent and GitHub has not confirmed it."


def look_up(wanted, run=gh):
    """The commit and branch of a pull request an agent proposed by number only. Reads; changes nothing."""
    repo, number = str(wanted.get("repo")), wanted.get("number")
    answer = {"phase": "effect_lookup", "key": str(wanted.get("key")), "commit": "", "branch": "", "detail": ""}
    if repo not in REPOS or type(number) is not int or number < 1:
        answer["detail"] = "This runner may not merge in that repository."
        return answer
    pr = look(run, repo, str(number))
    if pr is None:
        answer["detail"] = "The pull request could not be read."
    elif pr.get("state") != "OPEN":
        answer["detail"] = "It is not open."
    else:
        answer["commit"], answer["branch"] = str(pr.get("headRefOid")), str(pr.get("baseRefName"))
    return answer


def check_only(target, run=gh):
    """After a restart mid-merge: look, never merge."""
    found = TARGET.fullmatch(target or "")
    pr = look(run, found[1], found[2]) if found else None
    if pr and merged_as_approved(pr, found[3], found[4]):
        return "done", "Merged; confirmed afterwards."
    return "held", "The runner stopped while merging and the pull request does not show a merge."


class Runner:
    def __init__(self, state, post, run=gh):
        self.state, self.post, self.run = state, post, run
        os.makedirs(state, mode=0o700, exist_ok=True)

    def _path(self, note):
        return os.path.join(self.state, f"{note['work']}-{note['no']}-{note['approval_no']}.json")

    def _save(self, note):
        path = self._path(note)
        with open(path + ".new", "w", encoding="utf-8") as out:
            json.dump(note, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(path + ".new", path)

    def _notes(self):
        for name in sorted(os.listdir(self.state)):
            if name.endswith(".json"):
                try:
                    with open(os.path.join(self.state, name), encoding="utf-8") as saved:
                        yield json.load(saved)
                except (OSError, ValueError):
                    print(f"merge runner: {name} cannot be read", flush=True)

    def _ids(self, note, execution=None):
        return {"work": note["work"], "no": note["no"], "approval_no": note["approval_no"],
                "execution": execution or note["execution"]}

    def _report(self, note):
        if note["outcome"] != "skipped":
            never_started = note["outcome"] == "failed" and not note.get("started")
            try:
                self.post({"phase": "effect_result", **self._ids(note, NO_RUN if never_started else None),
                           "outcome": note["outcome"],
                           "detail": note["detail"]})
            except urllib.error.HTTPError as exc:
                if exc.code != 400:                    # 400: the record will never take it, so stop offering it
                    raise
                note["rejected"] = True
                print(f"{note['work']} {note['no']}: the record did not take '{note['outcome']}'", flush=True)
        note["reported"] = True
        self._save(note)

    def _act(self, note):
        def start():
            again = note.get("asked")
            note["asked"] = True
            self._save(note)
            asked_at = time.time()
            answer = self.post({"phase": "effect_start", "target": note["target"], **self._ids(note)}) or {}
            if not answer.get("ok"):
                # Refused after an earlier ask: that one may have been granted and its answer lost.
                return "unconfirmed" if again else False
            if time.time() - asked_at > GRANT_GOOD_S:
                return "unconfirmed"
            note["started"] = True                     # written before the request, so a restart only looks
            self._save(note)
            if time.time() - asked_at > GRANT_GOOD_S:  # looked at again after the write: nothing has been sent yet
                return "unconfirmed"
            return True
        if note.get("started"):
            note["outcome"], note["detail"] = check_only(note["target"], self.run)
        else:
            note["outcome"], note["detail"] = carry_out(note["target"], start, self.run)
        self._save(note)
        print(f"{note['work']} {note['no']}: {note['outcome']} ({note['detail']})", flush=True)

    def rejected(self):
        """Results the record would not take: kept on this Mac for the owner to look at."""
        return [note for note in self._notes() if note.get("rejected")]

    def step(self):
        """Finish what is unfinished, then take at most one new action."""
        for note in list(self._notes()):
            if not note.get("outcome"):
                self._act(note)
            if not note.get("reported"):
                self._report(note)
        offered = self.post({"phase": "effect_claim"}) or {}
        effect = offered.get("effect")
        if not effect:
            if offered.get("lookup"):
                self.post(look_up(offered["lookup"], self.run))
            return None
        note = {"work": str(uuid.UUID(str(effect["work"]))), "no": int(effect["no"]),
                "approval_no": int(effect["approval_no"]), "target": effect["target"], "execution": str(uuid.uuid4())}
        if os.path.exists(self._path(note)):           # already handled: the loop above reports it
            return None
        self._save(note)
        self._act(note)
        self._report(note)
        return note["outcome"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def poster():
    token = subprocess.run(["security", "find-generic-password", "-s", "minimoi_supervision", "-a", "sync_token_dev", "-w"],
                           capture_output=True, text=True, timeout=30, check=True).stdout.strip()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def post(body):
        req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                                              "User-Agent": "minimoi-merge-runner"})
        with opener.open(req, timeout=60) as answer:
            return json.loads(answer.read(65536) or b"{}")
    return post


def main():
    state = os.environ.get("MINIMOI_MERGE_RUNNER_DIR")
    if not state or not os.path.isabs(state):
        sys.exit("MINIMOI_MERGE_RUNNER_DIR must name an absolute folder")
    os.makedirs(state, mode=0o700, exist_ok=True)
    lock = open(os.path.join(state, "lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)      # one runner at a time
    except OSError:
        sys.exit("another merge runner is already running")
    runner = Runner(os.path.join(state, "effects"), poster())
    for note in runner.rejected():
        print(f"merge runner: the record never took '{note['outcome']}' for {note['target']}; check the pull request",
              flush=True)
    while True:
        try:
            runner.step()
        except Exception as exc:                       # the next pass tries again; a started merge is only checked
            print(f"merge runner: {type(exc).__name__}", flush=True)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
