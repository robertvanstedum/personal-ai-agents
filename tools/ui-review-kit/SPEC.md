```
Initiative:   INIT-2026-0038 MiniMoi product
Serves:       BRIEF_GUILD_FOUR_TABS_v0.1_2026-12-31.md
Purpose:      One shared, versioned copy of the UI review kit that any builder can install and run, so a design review can be reproduced without one person's machine or drive.
Departs:      Nothing
Supersedes:   None
Status:       draft   Claude Code   31 December 2026
```

# UI review kit in the repository, version 0.2.1

## Intent

- **Why:** the kit existed only on one unmerged local branch and on one external drive, so other builders could not reproduce a review.
- **Goal:** one source, with a version and install steps, that runs on a clean machine.
- **How we know it worked:** a clean runner installs it from the written steps, runs the viewer and produces phone (390) and desktop (1440) captures.

## What was built

| Part | What it does |
| --- | --- |
| `tools/ui-review-kit/` | Version 0.2.0 as recovered, with the changes listed in `CHANGELOG.md` under 0.2.1 |
| `package-lock.json` | Pins Playwright, so every machine installs the same browser driver |
| `test/viewer-proof.mjs` | Case V: drives the real viewer and saves pictures; fails if the preview did not change or the server answers beyond loopback |
| `.github/workflows/ui-review-kit.yml` | Runs the README's install steps on two clean runners when the kit changes, and keeps the captures |
| `scripts/ci/classify_release.py` | Counts the kit and its workflow as release-only: no service reads them, so a merge restarts nothing |

## Decisions

- **The kit is copied out of the checkout before it runs in CI.** A run inside the checkout could lean on other files of the repository without anyone noticing.
- **Two runners.** `clean-container` has no Chrome and no Playwright until the install steps, which is the clean-machine claim. `runner-chrome` has Chrome, so it also covers the Chrome command-line fallback that the first one skips.
- **The old branch was not merged.** The files were exported and cleaned first, because this repository is public and the old commit holds a person's name and a machine path.
- **Only synthetic material is published.** The template is sample data, and every capture kept by the workflow is made from it.

## Limits

Chromium only. No real phone, touch, Safari or screen reader. The full list is in `README.md`.
