# ui-review-kit changelog

Versioning: MAJOR when a package that passed before can fail for a reason that is not a defect in the package (new required files, changed contract). MINOR for new checks, features or states that old packages still satisfy. PATCH for fixes. `VERSION` and `package.json` carry the same number; every `results.json` records the kit version that produced it; a package may declare `kit_min_version` in `review.config.json`.

## 0.2.1 (2026-12-31)
- Installs on a clean machine: Playwright pinned in `package.json` and `package-lock.json`, install steps in the README, and a workflow that runs them on clean runners.
- `test/viewer-proof.mjs`: starts `bin/serve.mjs`, drives the viewer (design, state, width), saves phone and desktop pictures, and proves the server answers on loopback only.
- Fit for a public repository: no person's name and no machine path. The template's ledger owner is `Owner`; name the real owner in your own package. A self-test keeps home-folder paths out.
- `bin/sync.sh` needs `KIT_WORKING`; it no longer assumes one machine's folder, and `to-repo` is gone because the repository is the source.
- Self-test: the Chrome command-line case prints SKIP when there is no Chrome, where it used to count as a pass.
- The checks and the package contract are unchanged: a package that passed under 0.2.0 passes under 0.2.1.

## 0.2.0 (2026-10-07)
- Validator hardened after Codex's independent review: expected interaction and keyboard matrices are recomputed from config (no more accepting a partial list), cell identity and typed fields are checked, duplicate or extra cells fail, results.summary is recomputed.
- Review outcomes: a review entry needs `outcome` (cleared | changes_requested | rejected); only a `cleared` review of the current revision by someone other than the editor satisfies a gate; a blocking review fails `--strict-gates`.
- Stale evidence message says to regenerate with `bin/run.mjs`.
- Tab probe only expects the controls of an open modal dialog (inert background is by design); README states it is not an accessibility audit.
- `kit_min_version` in `review.config.json`.
- Self-test: 85 cases (52 at 0.1.0).

## 0.1.0 (2026-10-07)
- First release: viewer, serve, check, capture, validate, run, TEMPLATE, self-test. Consolidates `build-design-package` (viewer, capture.sh, frame.html) and `topic-workshop-design/verify.cjs`.
