# Starting a package: 6 steps

Run these from the kit root (`ui-review-kit/`). Policy lives in the UI collaboration standard (see README); this is only the procedure.

1. **Copy the template** next to the other work for the topic, one package per topic:
   `cp -R TEMPLATE ../my-topic-design && rm -f ../my-topic-design/ADOPT.md`
2. **Name the editor and revision.** Edit `REVISION.json`: `package`, `revision` (e.g. `r1`), `editor` (you), `status`. One editor at a time. Add the owner's name to `FEEDBACK_LEDGER.json` (`owner`) and record the owner's original instructions as `instruction` entries, with source.
3. **Wire the entry page.** Replace `index.html` (or point `entry`/`pages` at your pages). It must honour `?alt=<id>&state=<id>&bare=1` (`bare=1` hides the page's own lab/review controls). Edit `review.config.json`: alternatives, states (include long text, empty, error, loading/offline/permission where they apply), `required_states`, and `tokens` (source + version/hash of the shared tokens snapshot you used, and every deliberate departure). Keep the five baseline widths. Write `DESIGN.md` and a truthful `LIMITATIONS.md`.
4. **Add interaction checks** in `interactions.mjs` for the behaviours that matter (drafts, reorder, restore, dialogs). Remove the starter ones that do not apply.
5. **Run the loop until it is green:**
   `node bin/serve.mjs ../my-topic-design` (look at it in the viewer), then
   `node bin/check.mjs ../my-topic-design && node bin/capture.mjs ../my-topic-design && node bin/validate.mjs ../my-topic-design`
   Look at the screenshots yourself (the tools cannot judge visual quality). Fix and rerun. Any edit to the page invalidates earlier results; rerun check and capture.
6. **Hand off.** Fill `HANDOFF.md` (exact revision, next editor, requested output, validate summary). The next editor records `pickup` in the ledger before editing. Human gates (owner visual review, second-agent review, real-device/accessibility review) stay `pending` until recorded in the ledger with a source.
