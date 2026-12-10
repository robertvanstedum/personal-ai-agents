# Personas

One home for who MiniMoi's partners are, versioned and tuned over time. **Status: structure and defaults (draft 0.1.0), not wired.** Nothing here changes what runs: the running persona files stay where they are, under their existing pins, until the projection step (build step 4 of the persona lifecycle spec) switches a surface over, with the owner's approval.

Spec: `planning-studio/inbox/SPEC_PARTNER_PERSONA_LIFECYCLE_v0.1_2026-12-04.md` (v0.2 in review). Rules: minimoi-standards (DS, RV, TS-05, AG).

## Layers, and which wins

Defined in `precedence.json`. When layers disagree, the earlier one wins:

1. **Invariants** (`partners/<partner>/invariants.json`): what never changes without the owner's recorded decision.
2. **House manner** (`house/manner.md`): what every MiniMoi partner shares.
3. **Identity** (`partners/<partner>/identity.md`): who this partner is.
4. **Role** (`partners/<partner>/role.md`): the job, boundaries and hand-offs.
5. **Domain tone** (`partners/<partner>/tone/<domain>.md`): a few lines adjusting pace, formality and language for a domain. Never adds opinions or rules.

**Surface rules** (`surfaces/voice.md`, `surfaces/chat.md`) govern form only (length, lists, read-backs), never content. They are shared by all partners.

The owner's name is not written in these files. It is supplied from configuration (`owner_name`) when a surface's instructions are built, so the files stay private-safe in a public repository and reusable as a template.

## How a persona changes

- Anyone may propose; Master Craftsman may draft a candidate; Claude Code or Codex builds it; **only the owner approves**.
- A change is a new version of the partner's `manifest.json` with a line in `CHANGES.md`. Earlier versions stay in Git history; releases and per-environment pins come with build step 3.
- Behaviour is tested, not assumed (minimoi-standards TS-05): tone and identity cases run on each candidate, on both providers.

## Where persona text lives today

`SOURCES.md` lists every place each partner's character is written now, and what this structure draws from. Consolidation means these files become the source and the old places are generated from them or retired, one surface at a time.

## Kits

`kits/partner/`: the skeleton for a new partner (all layers). `kits/worker/`: the smaller skeleton for a worker agent such as the Delivery agent (identity and role; house manner applies to how its reports read).
