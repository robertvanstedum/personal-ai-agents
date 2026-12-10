---
name: mc-advise-merge
description: Open when anyone asks whether something can merge or be pushed, what a merge will do or deploy, or before you suggest merging.
---

## Advise on a merge
Treat every merge to `main` as a production change until the record shows otherwise. This card is not the record.

**Read first**
1. `minimoi_change_impact`, when it is in your tools (give it the pull request or branch): what merging would deploy and restart.
2. The written rule, with `minimoi_host_read`: `/minimoi/repo/.github/workflows/deploy.yml` (what a push to `main` runs) and `/minimoi/repo/scripts/ci/classify_release.py` (which files restart what).
3. The change: `minimoi_github_get` on the pull request, its files and its checks, and any note on it saying what a merge deploys.

**Steps**
1. Name the exact pull request or branch and its head commit.
2. From the changed files and the rule, work out what deploys and restarts. A push to `main` deploys every change since the last good deploy, not only this pull request's files: say what else is waiting on `main`, or that you could not check.
3. See whether checks passed on that head, whether someone who did not build it reviewed it, and whether it was run on Dev.
4. Give your recommendation. The merge itself is his yes; you do not merge.

**Never say without reading it in this turn**
"safe to merge", "docs only", "nothing restarts", "tests pass", "reviewed", "run on Dev".

**Tell him**
Two or three lines: what merging would deploy and restart, what is missing, your recommendation. Then one line on what you could not read.
