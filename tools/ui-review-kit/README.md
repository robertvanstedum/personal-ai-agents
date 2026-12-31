# UI review kit

An agent-neutral harness for MiniMoi UI design packages. Claude Code, Codex, Grok or a human run the same commands and produce the same evidence. Plain files, Node 20+. The kit code imports only Node; Playwright is found at runtime (optional for capture, required for `check`) and is pinned in `package-lock.json` for a clean machine.

Policy is **not** restated here. The official source is the UI collaboration standard, `UI_COLLABORATION_STANDARD.md` (see its "Tool contract"). It is kept in the private planning repository and is not published here. This kit implements that contract.

## The one-command workflow

Run from this folder (`ui-review-kit/`). `<pkg>` is a package folder.

```
node bin/serve.mjs <pkg>        # look at it: http://127.0.0.1:8899/viewer/index.html?pkg=/pkg/   (Ctrl+C to stop)
node bin/check.mjs <pkg>        # automated checks over alt x state x width (+ interactions) -> <pkg>/results.json
node bin/capture.mjs <pkg>      # screenshots for the same matrix -> <pkg>/screens/*.png + manifest.json
node bin/validate.mjs <pkg>     # exit 1 and print every failure unless the evidence is complete and passing
node bin/run.mjs <pkg>          # check + capture + validate in one go
node test/selftest.mjs          # prove the kit itself works (about 1-2 minutes)
node test/viewer-proof.mjs <pkg> <outdir>   # open the viewer, change design, state and width, save phone and desktop pictures
```

Then **look at the screenshots yourself**. Validation passing means the automated evidence is complete, not that the design is good.

Start a new package: copy `TEMPLATE/` and follow [`TEMPLATE/ADOPT.md`](TEMPLATE/ADOPT.md) (6 steps).

## Install on a clean machine

Needs Node 20+ and nothing else: no owner paths, no external drive, no installed Chrome.

```
git fetch origin
mkdir -p /tmp/kit && git archive origin/main tools/ui-review-kit | tar -x -C /tmp/kit     # or use the folder in your checkout
cd /tmp/kit/tools/ui-review-kit && cat VERSION
npm ci                                              # the pinned Playwright, nothing else
npx playwright install --with-deps chromium         # Linux; on a Mac leave out --with-deps
node test/selftest.mjs                              # the kit proves itself
```

If the machine already has Chrome and a Playwright module, skip the two install lines and use the configuration below.

`.github/workflows/ui-review-kit.yml` runs exactly this on two clean GitHub runners for every change to the kit, and keeps the captures as artifacts: `clean-container` has neither Chrome nor Playwright before the install lines, `runner-chrome` uses the runner's own Chrome.

## Where this lives, version, and who uses it

This kit is part of the Build area's official tools and methods, not one agent's scratch folder.

- **The one source:** `tools/ui-review-kit/` on `main` of this repository. Any other copy is a copy: refresh it from here (`KIT_WORKING=<folder> bin/sync.sh to-working`), never edit it by hand. The version is in `VERSION` and `package.json`; the history is `CHANGELOG.md`; what was built and why is `SPEC.md`.
- **Public repository.** Only the kit and its synthetic template belong here. Review packages, screenshots of real screens, feedback ledgers, private artwork and `kit.paths.json` stay out: keep packages in the private planning repository or a local working folder.
- **Who uses it:** every agent doing UI design work runs `bin/run.mjs` on its package before asking the owner to review, and records the kit version that produced the evidence (it is in `results.json`). An agent that cannot run Node, or must deviate, says so in the package's `LIMITATIONS.md`; it does not silently skip the checks.
- **Changing it:** any agent may propose a change. A change needs: the edit, a new or changed self-test case (`node test/selftest.mjs` must pass), a `CHANGELOG.md` entry and a version bump (see its rules), and a second agent's review of the actual diff. Do not edit a package's evidence to make it pass; fix the page or the package's config.
- **Packages** may require a newer kit with `"kit_min_version": "0.2.0"` in `review.config.json`.
- **Policy** stays in the UI collaboration standard; this kit implements its tool contract.

## Configuration (never tied to one agent's runtime)

Resolution order for each setting: **environment variable, then `kit.paths.json`, then `require('playwright')`/`PATH`, then common locations.** If nothing is found the tool stops and names the variable to set.

| Setting | Meaning |
|---|---|
| `CHROME_PATH` | Chrome/Chromium binary. Default: `PATH`, then standard macOS/Linux install locations. |
| `PLAYWRIGHT_MODULE` | Absolute path to a Playwright module folder (`.../node_modules/playwright`). Default: `require('playwright')` from the kit, the current directory or the package; then common global locations (Codex's runtime path is one fallback among several). |
| `PORT` | Port for `serve.mjs` (default 8899). `check`/`capture` use a private ephemeral port. |
| `KIT_PATHS` | Optional path to a `kit.paths.json` (also read from the current directory or the kit folder; see `kit.paths.example.json`). |
| `CAPTURE_METHOD` | `auto` (default), `playwright`, or `chrome-cli`. |

Narrow widths are **real CSS-pixel widths** with Playwright (viewport). Without Playwright, `capture.mjs --method=chrome-cli` renders the page inside `viewer/frame.html` (headless Chrome has a ~500px minimum window); those PNGs are labelled `chrome-cli-frame` in `screens/manifest.json` and are wider than the page at narrow widths. `check.mjs` needs Playwright; without it `validate` cannot pass.

## Package contract

A package is a folder (one topic = one editable package = one review entry point):

| File | Role |
|---|---|
| `index.html` (the `entry`) | The page. Loaded as `<entry>?alt=<alternative id>&state=<state id>&bare=1`. `bare=1` means the page hides its own review/lab controls. |
| `review.config.json` | Matrix, checks and tokens provenance (schema below). |
| `REVISION.json` | `{package, revision, editor, editor_since, status, based_on?, next_editor?}`. One named editor, one current revision. |
| `DESIGN.md` | Design/decision record, source instructions, alternatives and reasons. |
| `FEEDBACK_LEDGER.json` | Attributed feedback, owner instructions, decisions, pickups and human-gate records (see Ledger). |
| `screens/` | Screenshots `<alt>-<state>-<width>[-kb].png` (prefixed `<page>-` when there are several pages) and `manifest.json`. Generated. |
| `results.json` | Automated results tied to the revision and a source hash. Generated by `check.mjs`. |
| `LIMITATIONS.md` | What was not tested or is simulated. Must not be empty. |
| `HANDOFF.md` | Exact revision, next editor, requested output. Sender's statement only (see Handoff). |
| `interactions.mjs` | Optional executable checks. |

### `review.config.json`

```json
{
  "title": "...", "entry": "index.html",
  "pages": [{"id": "main", "label": "Main", "url": "optional-other-entry.html"}],
  "alternatives": [{"id": "a", "label": "A"}],
  "states": [{"id": "default", "label": "Default", "applies_to": ["a"]}],
  "required_states": ["default", "empty", "long", "error"],
  "widths": [320, 390, 768, 900, 1440],
  "keyboard_simulation": {"enabled": true, "shrink_px": 300, "applies_to_states": ["default"], "widths": [320, 390], "not_applicable": [{"state": "x", "reason": "no text field on this screen"}]},
  "interactions": "interactions.mjs",
  "checks": {"min_touch_target_px": 44, "require_accessible_names": true, "tab_order_probe": true, "long_text_state": "long"},
  "tokens": {"source": "...", "version": "...", "hash": "...", "deliberate_departures": [{"what": "...", "reason": "..."}]}
}
```

- `widths` defaults to the five baseline widths **320, 390, 768, 900, 1440, which are mandatory**; add more (e.g. 1280) but never remove one.
- Every alternative x state (honouring `applies_to`) x width is a matrix cell and must have a result and a screenshot. Keyboard-simulated variants (`-kb`, the viewport shrunk by `shrink_px`) are extra cells for the listed states and widths.
- `required_states` must exist in `states`; include long text/filenames, empty and error/unavailable (plus loading, offline, permission where they apply).
- `tokens`: `source` plus `version` or `hash`, and `deliberate_departures` (`[]` if none). Missing provenance fails validation.
- `interactions.mjs` default-exports `[{name, widths?, state?, alts?, run: async (page, ctx) => {}}]`. It runs per alternative on the default state at `widths` (default: every width in the config). Throw to fail (`ctx.assert` is `node:assert/strict`).

## Automated vs human

**Automated** (`check.mjs`, per matrix cell; `validate.mjs` recomputes pass/fail from the recorded data, so editing a `pass` flag by hand does nothing):

- every expected cell has exactly one result whose identity (page, alt, state, width, kb) matches the matrix, and typed fields (`loaded`, `noHorizontalOverflow`, `inputVisible` ...) are real booleans: a missing property fails;
- page loads; no uncaught page errors, `console.error` output or failed requests;
- no horizontal overflow (with offending elements named);
- touch targets: visible interactive elements under `min_touch_target_px` at widths <= 768 (selector and size listed; inline links inside running text are exempt);
- accessible names: visible controls (and `img` without `alt`) lacking a name by a DOM heuristic;
- Tab probe: every visible tabbable control gets focus by Tab; no keyboard trap;
- keyboard-simulated cells: the first text field fits and is not covered in the shortened viewport (`inputVisible` must be `true`; a state with no text field must be declared in `keyboard_simulation.not_applicable: [{state, reason}]`, which `validate` prints);
- the package's `interactions.mjs`: `validate` re-imports the module and recomputes the expected results (`name|alt|width` for each alternative and each declared width, default all config widths); `results.interactions` must match exactly (no missing, duplicate or unexpected entries) and `summary` counts must agree with the entries;
- `validate.mjs`: required files non-empty, config/baseline widths, required states, results for every cell, screenshots for every cell (valid PNG, right width, from this revision and these page files), `results.json` revision equals `REVISION.json`, stale evidence (page/config edited since the run), tokens provenance, ledger validity, approval integrity.

**Human gates** (reported by `validate` as `pending` unless the ledger records them with a source; no tool writes them):

1. Visual review by the owner (an `approval` entry by the ledger `owner`, with `scope {screen, state, revision}` and `source`).
2. Second-agent review (a `review` entry, `gate: "second_agent"`, `outcome: "cleared"`, by someone other than the editor).
3. Real-device / accessibility review (`review`, `gate: "device_accessibility"`, `outcome: "cleared"`).

A review gate is satisfied only by a `cleared` review for the **current** revision by someone who is not the editor. If the latest such review is `changes_requested` or `rejected`, `validate` prints the gate as `CHANGES REQUESTED (blocking)` with its `blockers`, and `--strict-gates` exits 1 (without the flag it is still printed prominently). Resolve the blockers and record a new `cleared` review.

Not covered by any automation (also written into every `results.json` as `not_covered`): real touch and devices, Safari/iOS/Firefox, screen readers, colour contrast and focus-indicator judgement, visual quality, persistence/backend, the real on-screen keyboard.

## Ledger (`FEEDBACK_LEDGER.json`)

`{owner, package?, entries[]}`. Entry: `{id, type, by, at, revision, text, ...}`; types `instruction`, `comment`, `reply`, `decision`, `approval`, `review`, `pickup`, `note`.

- `decision` needs `disposition` (accepted/changed/declined/deferred) and `source`.
- `approval` needs `by` equal to the ledger `owner`, `scope {screen, state, revision}` and `source`, and can never be `simulated`. The validator fails otherwise; tools cannot create approvals. An approval for an older revision is reported but does not satisfy the current gate.
- `review` needs `gate` (`second_agent` | `device_accessibility`), `outcome` (`cleared` | `changes_requested` | `rejected`), optional `blockers: [text]`, and `source`. Reviews of an older revision, or by the current editor, never satisfy a gate.
- `simulated: true` entries (from the viewer simulation) are noted, never counted as gates.
- Keep original owner instructions verbatim with their source; do not infer transcripts from summaries (standard, practice 6).

## Who edits, handoff and pickup

One named editor at a time (`REVISION.json`). Others may review without editing; reviews go in the ledger. `HANDOFF.md` is the **sender's** statement (revision, next editor, requested output). Receiving it is not acknowledgement: the next editor records actual pickup as a `pickup` ledger entry for that revision, then updates `REVISION.json`. If `REVISION.json` names `next_editor`, `validate` reports whether a matching pickup exists. Any page edit invalidates earlier results and screenshots (source hash), so the editor reruns `check` and `capture` before handing off.

## The viewer and the review simulation

`bin/serve.mjs <pkg>` serves the package under `/pkg/` and `viewer/` under `/viewer/` (127.0.0.1 only). The viewer (`viewer/index.html?pkg=/pkg/`) offers page, alternative, state and width controls (the five baseline widths plus an optional Desktop 1280), a keyboard-open toggle (**simulated**: the frame is `shrink_px` shorter), a header with revision/editor/status/results from `REVISION.json` and `results.json`, and tabs for the state/viewport **matrix** with the last outcome per cell, the **ledger**, and **tokens provenance** with the `not_covered` list.

The **Review (simulated)** tab and Comment mode demonstrate the target interaction from the standard: click an element inside the preview to anchor a comment (CSS selector path, text snippet, alternative, state, width, revision) with an attributed name; replies by named agents; resolve/reopen; owner disposition (accepted/changed/declined/deferred) with a revision reference; a previous-revision comparison placeholder; and **Export to ledger JSON**. Everything is stored only in `localStorage` and the banner says so: "Simulated: stored in this browser only. Not shared, not private storage." Exported entries are marked `simulated: true`.

### What this demonstrates locally vs what needs authenticated private persistence

| Demonstrated locally (simulation) | Needs authenticated, private persistence (not built) |
|---|---|
| Anchoring a comment to element + alt + state + width + revision | **Shared storage**: comments visible to the owner and every agent, not one browser |
| Typed author names, replies, resolve, disposition UI | **Identity**: verified people/agents; today anyone can type any name, so a disposition proves nothing |
| Export to ledger JSON for the editor to review | **Notification of agents**: telling the editor/reviewers when a comment, reply or disposition arrives |
| A placeholder for revision comparison | **Revision store**: frozen copies of each revision to diff and to re-anchor comments across revisions |
| Outdated-revision flag on a comment | **Access control and backup**: private feedback stays private, in approved backed-up storage |

No service, storage or tool is provisioned or installed by this kit.

## Limitations of the kit

- Chromium only; no real touch (the viewport is resized, not a mobile device emulation: no `isMobile`, touch events or mobile viewport-meta behaviour).
- The accessible-name, touch-target and Tab checks are heuristics. They miss what a screen reader or a hand would find.
- The Tab probe only expects visible controls that are tabbable: it **excludes `tabindex=-1` controls** (and anything inert/hidden), so it is **not an accessibility audit**; it finds unreachable controls and focus traps, nothing about focus order quality, focus visibility, labels read aloud or modal behaviour.
- `validate` imports the package's `interactions.mjs` (the same trusted code `check` runs).
- Evidence is tamper-evident (hash/revision tied) but not tamper-proof: someone can regenerate or hand-edit files. The ledger is a record, not an access-controlled system.
- Elements clipped by `overflow:hidden` ancestors, content inside iframes, shadow DOM and canvas are not probed.
- Comment mode needs a same-origin page (the server provides this).
- `chrome-cli` capture is a fallback: whole-window PNGs, no full-page capture, no automated checks.

## Proposed standard changes (not applied; for the owner to decide)

1. **Name the reference tooling.** Add a pointer from "Tool contract" to this kit, and state the entry-URL contract (`?alt=&state=&bare=1`) and the package file list, so the contract is one definition. Reason: today two agents could interpret "browser entry point" differently.
2. **State numeric defaults.** Touch targets 44 CSS px minimum at widths up to 768; keyboard approximation = viewport 300px shorter at 320/390; short-viewport check applies to composer/input screens. Reason: the standard lists the checks but not thresholds, so results are not comparable between agents.
3. **Define the three human gates and who may record them.** Owner visual review (ledger approval by the owner), second-agent review (different from the editor) and real-device/accessibility review, each recorded with a source; automation reports them pending. Reason: practice 8 mentions the second agent and practice 7 the limits of automation, but not how completion is recorded.
4. **Say where pickup is recorded.** A `pickup` entry in the package ledger by the receiving editor for the exact revision. Reason: practice 5 requires separate pickup but names no location.
5. **Evidence must be tied to the revision and page files.** Results and screenshots from another revision, or from before the last page edit, do not count. Reason: otherwise a validator can pass stale evidence.
6. **Define a default required-state set** (default, empty, long text/filenames, error/unavailable; loading, offline, permission where applicable) with a rule that a package states why one is not applicable. Reason: practice 4 says "where applicable" without a checklist; this kit currently trusts `required_states`.
7. **Treat simulated review data as non-authoritative.** Entries from a simulation are inputs for the editor, never approvals or dispositions of record. Reason: the viewer lets anyone type any name.
