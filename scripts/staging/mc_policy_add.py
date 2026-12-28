#!/usr/bin/env python3
"""Add tool rules to the staging host's installed MC policy, and record the approval they were added under.

Staging only. The read-only reading rules (``ALLOWED``) need nothing more. A rule that changes something (``CHANGING``)
is added only with ``--owner-approved-change`` and only if it asks for the owner's exact approval of each use; one the
owner approved to act without that (``STANDING``) needs the same flag. The rows are copied from services/mc_operations/policy/mc-policy.example.json, so nothing is written by
hand. Both files are backed up first. Nothing else in the policy changes, and a rule that is already there is left as it
is. The portal re-reads the files when they change; the change revokes turns that are live at that moment. Put the new
policy in force at once, or MC's next tool call does it and is itself refused (tool_policy_changed, 24 December 2026):

    docker exec minimoi-portal python3 -m minimoi_portal.guild_ui.mc_tools_wiring activate-policy


    python3 mc_policy_add.py --policy P --authority A --example E --revision R --words "<his words, and where said>" \
        change_impact_v1 live_status_v1 work_status_v1
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path


ALLOWED = ("change_impact_v1", "live_status_v1", "work_status_v1", "build_log_view_v1", "build_log_item_v1",
           "morning_refresh_v1", "shared_lookup_v1", "work_threads_read_v1", "agent_notes_read_v1",
           "actions_read_v1", "tutor_read_v1")
# Rules that change something. Each is added only with --owner-approved-change, only if the example row asks for the
# owner's exact approval of every single use (tier 3), and only because the owner approved that rule for staging by name.
# build_log_status_v1: issue 950, approved for staging on 23 December 2026.
CHANGING = ("build_log_status_v1",)
# Rules that act without a yes for each use (tier 2, standing). Added only with --owner-approved-change and only because the
# owner decided it. thread_ask_v1: specs/mm13-path2.md section 4, his decision of 24 December 2026 that MC may ask.
# escalate_v1: section 9, his decision of the same day that escalations have a severity and may reach him at any hour.
# actions_write_v1: specs/action-log.md, his decision of 25 December 2026 that "save this for later" is one sentence and he
# is asked nothing. It writes only to his Action Log, through the task service, which checks MC's seat again.
# tutor_save_v1: specs/partners-on-production.md, his decision of 27 December 2026 that a partner saves at a tutor on his word.
# curator_save_v1: specs/partner-saves-to-curator.md, his decision of 28 December 2026: a link into his own Library, on his word.
STANDING = ("thread_ask_v1", "escalate_v1", "actions_write_v1", "tutor_save_v1", "curator_save_v1")
REF_MAX = 300


def digest_of(doc: dict) -> str:
    """The same canonical digest as core.mc_tools.policy.digest_of."""
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                          .encode("utf-8")).hexdigest()


def _install(path: Path, doc: dict) -> None:
    """Replace the file whole, keeping its mode and owner."""
    stat = path.stat()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".policy-")
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(json.dumps(doc, indent=2) + "\n")
    os.chmod(tmp, stat.st_mode & 0o777)
    try:
        os.chown(tmp, stat.st_uid, stat.st_gid)
    except PermissionError:
        pass
    os.replace(tmp, path)


def add(policy_path: Path, authority_path: Path, example_path: Path, handlers: list[str], revision: str,
        words: str, now=None, owner_approved_change: bool = False) -> dict:
    policy = json.loads(policy_path.read_text("utf-8"))
    authority = json.loads(authority_path.read_text("utf-8"))
    if authority.get("digest") != digest_of(policy):
        raise SystemExit("the installed policy and its authority record do not match: nothing was changed")
    if "staging" not in str(policy.get("revision")):
        raise SystemExit("the installed policy is not a staging revision: nothing was changed")
    if not words.strip():
        raise SystemExit("the approval words are empty: nothing was changed")
    if len(words.strip()) > REF_MAX:
        raise SystemExit(f"the approval words are over {REF_MAX} characters and would be cut: nothing was changed")
    changing = [h for h in handlers if h in CHANGING + STANDING]
    if changing and not owner_approved_change:
        raise SystemExit(f"{', '.join(changing)} changes something and needs --owner-approved-change: nothing was changed")
    other = [h for h in handlers if h not in ALLOWED + CHANGING + STANDING]
    if other:
        raise SystemExit(f"this script adds only {', '.join(ALLOWED + CHANGING + STANDING)}, not {', '.join(other)}: "
                         "nothing was changed")
    rows = {row["handler"]: row for row in json.loads(example_path.read_text("utf-8"))["rules"]}
    missing = [h for h in handlers if h not in rows]
    if missing:
        raise SystemExit(f"not in the example policy: {', '.join(missing)}: nothing was changed")
    wider = [h for h in handlers if h not in changing and rows[h].get("tier") != 1]
    if wider:
        raise SystemExit(f"not a tier 1 rule: {', '.join(wider)}: nothing was changed")
    asks = {**dict.fromkeys(CHANGING, (3, "exact")), **dict.fromkeys(STANDING, (2, "standing"))}
    loose = [h for h in changing if (rows[h].get("tier"), rows[h].get("approval")) != asks[h]]
    if loose:
        raise SystemExit(f"not the approval this script may add it with: {', '.join(loose)}: nothing was changed")
    have = {row["handler"] for row in policy["rules"]}
    added = [h for h in handlers if h not in have]
    if not added:
        return {"added": [], "revision": policy["revision"], "digest": authority["digest"]}
    policy["rules"] += [rows[h] for h in added]
    policy["revision"] = revision
    at = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    record = {"schema": "mc-policy-authority/1", "revision": revision, "digest": digest_of(policy),
              "approved_by": "robert", "approved_at": at, "ref": words.strip()}
    stamp = at.replace("-", "").replace(":", "")
    for path in (policy_path, authority_path):
        shutil.copy2(path, path.with_name(f"{path.name}.before-{stamp}"))
    _install(policy_path, policy)
    _install(authority_path, record)
    return {"added": added, "revision": revision, "digest": record["digest"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("policy", "authority", "example"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--words", required=True)
    parser.add_argument("--owner-approved-change", action="store_true",
                        help="the owner approved this changing rule for staging by name; his words go in --words")
    parser.add_argument("handlers", nargs="+")
    args = parser.parse_args()
    print(json.dumps(add(args.policy, args.authority, args.example, args.handlers, args.revision, args.words,
                         owner_approved_change=args.owner_approved_change)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
