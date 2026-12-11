---
name: mc-confirm-release
description: Open when anyone asks whether something is live, released, deployed, merged or running on production or Dev (staging), or whether a deploy, CI or GitHub Actions run is in progress or finished.
---

## Confirm a release

**Read first, in this order**
1. `minimoi_live_status`, when it is in your tools: what is live on production and on staging. A deploy record is not a health check.
2. The delivery record, with `minimoi_host_read`. Production: `/minimoi/docs/delivery/PRODUCTION.md` (and `PRODUCTION.json` beside it), written only after a verified deploy, so it is the authority on what production runs and when. On Dev, `/minimoi/docs/delivery/DEV.md` first: what Dev runs and the commits `main` lacks. `DEV.md` exists only on Dev. Production deploys from `main`, and a merge alone is not proof that it did. If the file is missing, say so, then use GitHub's `main`.
3. Live GitHub, for a run newer than the record: `minimoi_github_get` with path `/repos/robertvanstedum/personal-ai-agents/actions/runs` and status `in_progress`, then the recent runs.

**Steps**
1. Place each item: in production, on Dev only, or still open.
2. If GitHub says rate_limited, say so in one short line and answer from the delivery record.
3. The cached repository-awareness block comes last, always with its age ("as of 05:17 UTC, 46 min ago"); never present a cached in-progress run as current.
4. You can read GitHub; you cannot start or cancel anything there.

**Never say without reading it in this turn**
"live", "deployed", "released", "done". A merged pull request, published code or a green test is not proof of a deploy, and reading a spec or a test is not running it.

**Tell him**
The answer first, short, with the run link and the time of the reading. Then what you could not read.
