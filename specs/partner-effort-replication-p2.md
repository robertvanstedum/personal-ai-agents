```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_FOLLOW_THROUGH_v0.1.md · Book v0.6 tasks 1.10, 6.10 and 7.1–7.3
Purpose:      Measure the effort the owner still supplies and locate local assumptions before preparing a second installation.
Departs:      Nothing
Supersedes:   None
Status:       first private implementation · Codex · 30 December 2026
```

# What still depends on the owner?

Both commands run on demand. Use a private owner-only output folder outside repositories. They create new private JSON and Markdown files through the existing partner learning tool. They do not run a job, publish reports, change a role or provision an installation.

## Owner effort

Run `python -m scripts.partner_learning PRIVATE_FOLDER owner-effort PACKET --permitted`. Only use a currently authorised, reviewed selection of production events from one installation. A message, a handoff file and a request can describe the same intervention. Identify the underlying event once and use a stable fingerprint across sources. Count an owner's decision separately from time spent repeating or carrying someone else's work. An approval by itself is not a rescue.

The packet uses schema owner-effort/1, an installation identifier, environment production, an IANA timezone and a days array. At packet, day and event level set access_current and evaluation_allowed to true. The tool refuses private, revoked, off_record, withdrawn and uat flags. It relies on the reviewer for genuine identities, access, completeness and correct classification.

Each day supplies day in YYYY-MM-DD form, boolean decisions_checked, internal_checked and external_checked, and an events array. Set a coverage check true only if the corresponding source coverage is complete, including manual relays outside MiniMoi. Include an empty day only if it was actually observed.

Every event repeats installation and environment and gives event_sha256 as a lowercase SHA-256, a timezone-aware at, channel internal or external and a kind. Count one help event under its principal kind, relay, repeat, correction or intervention. A decision uses kind decision and category delivery, planning, operations or other. Include complete, wrong, uncertain and unintended_write as booleans or null, plus recovery_seconds as a nonnegative integer or null. Record one underlying decision once, including when both partners contribute. Repeated identical event rows count once. Conflicting copies require reconciliation.

The table reports the actual supplied counts for each local day. External help is part of the total. The rate is interventions divided by decisions times 100. Partial coverage or no decisions leaves it unknown. The first and last supplied days are compared only with matching case proportions, complete coverage and known outcomes. A later unintended write or a worse completion, error or uncertainty rate blocks a favourable comparison. Check recovery durations in the JSON. They are not part of the rate. The calculation describes observations and cannot establish the cause. No baseline can be derived from staging chats.

## Preparing for a second installation

Run `python -m scripts.partner_learning PRIVATE_FOLDER replica-inventory` from the full source edition being assessed. Both release pins must match the reviewed versions or the tool stops for an updated inventory. The fixed list in scripts/partner_learning/replica.py covers ten source files. It includes the names catalogue, briefing, correction and grant checks and both current roles and voice configurations. Missing, linked or oversized files stop the inspection. The checker reads the principal from the catalogue and reports matching line numbers, local path and address patterns and file fingerprints. It does not include the lines themselves.

Review each flagged line before reuse. A name in a permission check may be a necessary guard. Preserve the check and supply the correct local identity through configuration before onboarding a second owner. Review operating jobs, backups, credentials, seats, workstation assumptions, approval routes and unscanned material separately. A clean inventory cannot prove independence.

Reuse the reviewed method, tools and role structure. Start without inherited conversations, credentials, grants, corrections or competence claims. Before claiming independence, verify a clean start, separate work, one mutually authorised exchange, disconnection, revocation and recovery on both sides. This command performs none of those live actions.
