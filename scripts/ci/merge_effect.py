#!/usr/bin/env python3
"""What merging a change into main will deploy: the release class, and what is built and restarted.

The rules are classify_release.py's, the same ones deploy.yml applies; this module only asks them and words the answer.
It is read-only: it runs ``git`` to list changed paths and may read GitHub's public run list. Importable:

* ``merge_effect(paths)``: the effect of a list of changed paths.
* ``merge_reading(head, main, repository=...)``: the most that merging ``head`` into ``main`` can deploy, counting
  what is on main since the last successful deploy, with the time and source of the reading.
* ``render(reading)``: that reading as a short Markdown note.

merge-note.yml puts the note on every pull request to main.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

if __package__:
    from . import classify_release as rules
else:                                                      # run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import classify_release as rules

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "scripts/ci/classify_release.py"
MARKER = "<!-- merge-effect -->"
RELEASE_NOTES = "config/release_notes.json"             # what both partners tell the owner is in production

# Containers deploy_scoped_release.sh recreates beside a service because they run its image. Each only where it has
# been switched on on the host. tests/test_merge_effect.py fails if the release script gains one that is not here.
COMPANIONS = {
    "portal": ("vault-ask", "vault-ask-mc", "supervisor", "runtime-witness", "cos-board"),
    "cos-scheduler": ("partnership-tasks", "partnership-worker", "helper-apprentice", "helper-ea"),
}

# Every scoped service release also names this optional worker when the host has its overlay.
SHARED_COMPANIONS = ("assurance",)

# A change to one of these changes how releases are decided or carried out.
RELEASE_RULE_FILES = frozenset({
    "scripts/ci/classify_release.py", "scripts/ci/merge_effect.py", "scripts/ci/release_base.sh",
    ".github/workflows/deploy.yml", ".github/workflows/merge-note.yml", "scripts/operations/deploy_scoped_release.sh",
})


def merge_effect(paths: list[str], compose_diff: Optional[Callable] = None, root: Path = ROOT,
                 assurance_installed: bool = False) -> dict:
    """The effect of releasing these changed paths. Pure apart from reading two repository files under ``root``.

    ``assurance_installed`` is a host fact. The merge note cannot see the production host, so it stays false
    unless the caller says the worker overlay is installed. The worker is then named only on that host.
    """
    paths = [item.strip() for item in paths if item.strip()]
    release_class, services = rules.classify(paths, compose_diff)
    stacks = rules.guildhall(paths, services)
    release_class = rules.release_class_with_stacks(release_class, stacks, paths, rules.shipped_host_scripts(root))
    try:
        held = rules.mc_agent_changes(paths, rules.mc_image_sources(root))
    except OSError:
        held = None
    return {
        "release_class": release_class,
        "services": list(services),
        "companions": [name for service in services for name in COMPANIONS.get(service, ())]
                      + (list(SHARED_COMPANIONS) if services and assurance_installed else []),
        "guildhall": stacks["guildhall"],
        "guildhall_reasons": stacks["reasons"],
        "rooms_worker_image": stacks["rooms_worker_image"],
        "mc_image_files": held,
        "full_because": [p for p in paths if rules.classify([p], compose_diff)[0] == "full"] if release_class == "full" else [],
        "rule_files": sorted(set(paths) & RELEASE_RULE_FILES),
        "changed_paths": len(paths),
        "release_notes_changed": RELEASE_NOTES in paths,
    }


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def _is_ancestor(root: Path, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", older, newer],
                          capture_output=True).returncode == 0


def _merged(root: Path, main: str, head: str) -> str:
    """What main holds after the merge: ``head`` itself when it already contains main, else a trial merge's tree.
    Raises CalledProcessError when the two conflict. Changes no branch, index or work tree."""
    if _is_ancestor(root, main, head):
        return head
    return _git(root, "merge-tree", "--write-tree", main, head).splitlines()[0]


def _effect_since(root: Path, bases: list[str], head: str) -> dict:
    """The effect of releasing everything in ``head`` that differs from any of ``bases``."""
    paths: dict[str, None] = {}                            # an ordered set
    composed = []
    for base in bases:
        # The same listing deploy.yml gives the classifier.
        changed = _git(root, "diff", "--name-only", base, head).splitlines()
        paths.update(dict.fromkeys(changed))
        if rules.PROD_COMPOSE in changed:
            composed.append(rules.git_compose_diff(base, head, cwd=root))

    def compose_diff() -> Optional[tuple[str, ...]]:
        found = [diff() for diff in composed]
        if any(services is None for services in found):
            return None
        return tuple(s for s in rules.ALL_SERVICES if any(s in services for services in found))

    return merge_effect(list(paths), compose_diff, root)


def _fetch_json(url: str) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "release-reading",
               "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
        return json.load(response)


def last_deployed_commit(repository: str, fetch: Callable[[str], dict] = _fetch_json) -> Optional[str]:
    """The commit of the last push to main whose ``deploy`` job succeeded: deploy.yml's own rule for what a release
    is measured from. None when none of the last 20 successful runs deployed. Raises OSError or ValueError when
    GitHub cannot be read."""
    api = f"https://api.github.com/repos/{repository}/actions"
    runs = fetch(f"{api}/workflows/deploy.yml/runs?branch=main&event=push&status=success&per_page=20")
    for run in runs.get("workflow_runs", []):
        jobs = fetch(f"{api}/runs/{run['id']}/jobs").get("jobs", [])
        if any(job.get("name") == "deploy" and job.get("conclusion") == "success" for job in jobs):
            return run["head_sha"]
    return None


def merge_reading(head: str = "HEAD", main: str = "origin/main", *, repository: Optional[str] = None,
                  root: Path = ROOT, fetch: Callable[[str], dict] = _fetch_json,
                  now: Optional[datetime] = None) -> dict:
    """What merging ``head`` into ``main`` will deploy.

    ``own`` is this change alone. ``deploys`` is the most the merge can deploy: this change together with everything
    on main since the last successful deploy. Both count, because a deploy of main may still be running: if it
    succeeds first, only ``own`` is deployed (a revert of it restarts what it restarted); if it does not, everything
    since the last successful one is. ``deployed_commit`` is None when it could not be established (``deployed_note``
    says why), and ``deploys`` then equals ``own``, which is also what deploy.yml falls back to.
    """
    main_sha = _git(root, "rev-parse", f"{main}^{{commit}}")
    head_sha = _git(root, "rev-parse", f"{head}^{{commit}}")
    merged = _merged(root, main_sha, head_sha)
    deployed, note = None, ""
    if not repository:
        note = "no repository named"
    else:
        try:
            deployed = last_deployed_commit(repository, fetch)
            note = "" if deployed else "no successful deploy among the recent runs"
        except (OSError, ValueError, KeyError) as error:
            note = f"GitHub could not be read ({type(error).__name__})"
    if deployed and not _is_ancestor(root, deployed, main_sha):
        deployed, note = None, "the last deployed commit is not part of main"
    own = _effect_since(root, [main_sha], merged)
    deploys = _effect_since(root, [deployed, main_sha], merged) if deployed and deployed != main_sha else own
    return {
        "deploys": deploys,
        "own": own,
        "head": head_sha,
        "main": main_sha,
        "deployed_commit": deployed,
        "deployed_note": note,
        "waiting_paths": len(_git(root, "diff", "--name-only", deployed, main_sha).splitlines()) if deployed else 0,
        "read_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%MZ"),
        "source": SOURCE,
    }


def headline(effect: dict) -> str:
    """One line: the release class and what restarts."""
    kind, services = effect["release_class"], effect["services"]
    if kind == "documents":
        return "documents only: nothing is built and no service restarts"
    if kind == "host":
        return "host tools only: nothing is built and no service restarts"
    if kind == "guildhall":
        return "Guildhall only: no main service restarts"
    if kind == "full":
        return f"full release, all {len(services)} services are rebuilt and restarted"
    return f"{len(services)} of {len(rules.ALL_SERVICES)} services restart: {', '.join(services)}"


def _code(value: str) -> str:
    return "`" + value.replace("`", "'") + "`"


def _listed(names: list[str], limit: int = 5) -> str:
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(_code(name) for name in names[:limit]) + more


def render(reading: dict) -> str:
    effect, own = reading["deploys"], reading["own"]
    kind = effect["release_class"]
    lines = [MARKER, f"## What a merge deploys — {headline(effect)}", ""]
    if kind == "documents":
        lines.append("- **Still reaches production:** `docs/specs`, the design documents and the sync's other files are "
                     "published to the host, with no restart.")
    else:
        if effect["services"]:
            lines.append(f"- **Rebuilt and restarted:** {', '.join(effect['services'])}")
        else:
            lines.append("- **Restarted:** no main service")
        if effect["companions"]:
            lines.append(f"- **Recreated with them, where switched on:** {', '.join(effect['companions'])}")
        guildhall = "refreshed, if switched on (" + "; ".join(effect["guildhall_reasons"]) + ")" if effect["guildhall"] else "not touched"
        lines.append(f"- **Guildhall:** {guildhall}")
        lines.append("- **Also, on every deploy:** host tools, the production Compose files and documents are installed from this commit.")
    if effect["full_because"]:
        lines.append(f"- **Why full:** {_listed(effect['full_because'])}")
    held = effect["mc_image_files"]
    if held is None:
        lines.append("- **Master Craftsman's image:** could not be checked.")
    elif held:
        lines.append(f"- **Master Craftsman's image:** a merge does **not** release it. It holds {len(held)} changed "
                     f"file(s) ({_listed(held, 3)}), which need an `mc-agent-v*` tag.")
    if effect["services"] and not effect["release_notes_changed"]:
        lines.append(f"- **Release notes not changed** ({_code(RELEASE_NOTES)}). Both partners tell the owner from them what "
                     "is in production. Update them if this adds a feature or switches one on or off; a repair alone needs nothing.")
    if reading["deployed_commit"] and reading["waiting_paths"]:
        lines.append(f"- **Already on main, not yet recorded as deployed:** {reading['waiting_paths']} changed file(s). "
                     "The headline counts them as well as this change: unless their deploy finishes first, this merge "
                     f"deploys them too. This change alone: {headline(own)}.")
    if not reading["deployed_commit"]:
        lines.append(f"- **Last deploy not established** ({reading['deployed_note']}): measured against `main` only.")
    if own["rule_files"]:
        lines.append(f"- **This change edits the release rules or pipeline** ({_listed(own['rule_files'])}). The note is "
                     "worked out with the changed rules; review them.")
    against = (f"last successful deploy `{reading['deployed_commit'][:8]}`" if reading["deployed_commit"]
               else f"main `{reading['main'][:8]}`")
    lines += ["", f"<sub>Measured from {against}, with main at `{reading['main'][:8]}`. Read {reading['read_at']} from "
                  f"`{reading['source']}`. It goes out of date if main moves or a deploy finishes or fails: re-run the "
                  "check to refresh.</sub>"]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="What merging --head into --main will deploy.")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument("--main", default="origin/main")
    parser.add_argument("--repository", help="owner/name, to read the last successful deploy")
    parser.add_argument("--json", action="store_true", help="print the reading as JSON instead of the note")
    parser.add_argument("--out", type=Path, help="also write the note to this file")
    args = parser.parse_args()
    reading = merge_reading(args.head, args.main, repository=args.repository)
    note = render(reading)
    if args.out:
        args.out.write_text(note, encoding="utf-8")
    print(json.dumps(reading) if args.json else note, end="" if not args.json else "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
