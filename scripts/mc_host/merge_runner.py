"""Carries out the merges the owner approved on a staging work thread (Spec 60 section 6), with his GitHub sign-in.

It asks staging's portal for one approved action, checks that the pull request is still exactly what was approved, merges
it once, and reports what happened. It never merges into main (that releases to production), never deletes a branch,
never overrides a rule of the repository, and never tries again when it cannot tell whether a merge happened.

Stdlib only. It keeps a note of each action before it acts, so a restart checks rather than repeats.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = "https://dev.minimoi.ai/internal/supervision/v1/worker"          # staging only
REPOS = ("robertvanstedum/personal-ai-agents",)
NEVER_INTO = ("main", "master")
TARGET = re.compile(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#([1-9][0-9]{0,6})@([0-9a-f]{40})>"
                    r"([A-Za-z0-9_][A-Za-z0-9._/-]{0,99})")
POLL_S = 30
GH_S = 90
GH = os.environ.get("MINIMOI_GH") or "/opt/homebrew/bin/gh"


def gh(args):
    """(exit code, output, errors); exit code None when no answer came in time."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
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


def carry_out(target, started, run=gh):
    """(outcome, words). ``started`` is called just before the one command that changes anything."""
    found = TARGET.fullmatch(target or "")
    if not found:
        return "failed", "The action could not be read. Nothing was tried."
    repo, number, sha, branch = found.groups()
    if repo not in REPOS:
        return "failed", "This runner may not merge in that repository. Nothing was tried."
    if branch in NEVER_INTO:
        return "failed", "It would merge into main, which releases to production. Nothing was tried."
    home = _json(run, ["repo", "view", repo, "--json", "defaultBranchRef"])
    pr = look(run, repo, number)
    if pr is None or not home:
        return "failed", "The pull request could not be read. Nothing was tried."
    if merged_as_approved(pr, sha, branch):
        return "done", "It was already merged."
    why = ("It is not open." if pr.get("state") != "OPEN" else
           "It is still a draft." if pr.get("isDraft") else
           "It now points at a different branch than you approved." if pr.get("baseRefName") != branch else
           "It has changed since it was proposed." if pr.get("headRefOid") != sha else
           "That is the repository's main branch." if branch == (home.get("defaultBranchRef") or {}).get("name") else None)
    if why:
        return "failed", why + " Nothing was tried."
    started()
    code, _, err = run(["pr", "merge", number, "--repo", repo, "--merge", "--match-head-commit", sha])
    after = look(run, repo, number)
    if after and merged_as_approved(after, sha, branch):
        return "done", "Merged."
    if code not in (0, None) and after and after.get("state") == "OPEN":
        return "failed", "GitHub refused it: " + first_line(err)
    return "held", "The merge was sent and GitHub has not confirmed it."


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
                with open(os.path.join(self.state, name), encoding="utf-8") as saved:
                    yield json.load(saved)

    def _report(self, note):
        try:
            self.post({"phase": "effect_result", "work": note["work"], "no": note["no"], "outcome": note["outcome"],
                       "detail": note["detail"]})
        except urllib.error.HTTPError as exc:
            if exc.code != 400:                        # 400: the record will never take it, so stop offering it
                raise
            print(f"{note['work']} {note['no']}: the record did not take the result", flush=True)
        note["reported"] = True
        self._save(note)

    def _act(self, note):
        def started():
            note["started"] = True
            self._save(note)
        if note.get("started"):
            note["outcome"], note["detail"] = check_only(note["target"], self.run)
        else:
            note["outcome"], note["detail"] = carry_out(note["target"], started, self.run)
        self._save(note)
        print(f"{note['work']} {note['no']}: {note['outcome']} ({note['detail']})", flush=True)

    def step(self):
        """Finish what is unfinished, then take at most one new action."""
        for note in list(self._notes()):
            if not note.get("outcome"):
                self._act(note)
            if not note.get("reported"):
                self._report(note)
        effect = (self.post({"phase": "effect_claim"}) or {}).get("effect")
        if not effect:
            return None
        note = {k: effect[k] for k in ("work", "no", "approval_no", "target")}
        note["no"], note["approval_no"] = int(note["no"]), int(note["approval_no"])
        note["work"] = re.sub(r"[^0-9a-f-]", "", str(note["work"]))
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
    runner = Runner(os.path.join(state, "effects"), poster())
    while True:
        try:
            runner.step()
        except Exception as exc:                       # the next pass tries again; a started merge is only checked
            print(f"merge runner: {type(exc).__name__}", flush=True)
        time.sleep(POLL_S)


if __name__ == "__main__":
    main()
