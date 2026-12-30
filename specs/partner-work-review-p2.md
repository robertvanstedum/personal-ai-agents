```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md · P2_INTELLIGENT_PARTNERSHIP.md v1.1
Purpose:      Let a reviewer check commitments, corrections, advice, effects and improvement without acting on behalf of the owner.
Departs:      Nothing
Supersedes:   None
Status:       implemented for private review · Codex · 30 December 2026
```

# What can the partners justify from the evidence?

When a partner says something changed, the owner should be able to ask what changed, when it became known and why it matters. These three commands give a reviewer a way to check the answer. They read explicitly selected files. No command contacts a partner, delivers a message, makes a filing, changes rights or writes to the Vault. The reviewer must confirm current permission for the selection. Keep the input and output outside repositories in private storage. The output directory must already exist, belong to the caller and be accessible only to that caller.

```sh
python -m scripts.partner_learning "$PRIVATE" work-review MC "$WORK" --permitted
python -m scripts.partner_learning "$PRIVATE" work-review CoS "$WORK" --permitted
python -m scripts.partner_learning "$PRIVATE" compare-periods "$DAYS" --permitted
python -m scripts.partner_learning "$PRIVATE" recovery-inventory "$INVENTORY" --permitted
```

Each command saves a new dated Markdown summary and a private JSON record. The work record includes the admitted wording and references. Keep each reader's output separate. Removing permission requires a new selection and review. These commands cannot find a withdrawal missing from the input or revoke an existing exported report.

## One piece of work, one reader at a time

Use schema `work-review/1` with environment `staging`, installation, decision_id, scope, decision_time, review_time and events. The scope identifies the work where a correction could apply. Use a dated time with a timezone, or `unknown` for the original decision if it cannot be reconstructed. Each event follows the decision trace format and repeats the installation, environment and decision identifier. The packet and events require true access_current and evaluation_allowed. Privacy, withdrawal, off-record, revoked and UAT restrictions override a positive grant. A shared publication needs a separate available_at for each role.

The report keeps the two time views and separates copies from originals. The following checks require originals marked origin_verified with a source origin and recorded_at. The input producer is responsible for verifying those originals. A repeated occurrence of one source revision and claim must agree on the structured details. Missing access, an unverified origin or a late arrival cannot substitute for evidence. An incomplete selection can leave out conflicting evidence.

### Who took responsibility?

A choice with decision scope, accepted true and an owner identifies a commitment. The wording says what was accepted. A single unopposed acceptance gives a name. Multiple acceptances or an opposing choice leave responsibility unclear. An optional review_at identifies when to check back. An elapsed review date alone cannot establish a missed commitment.

A newly available verified original marked material_change gets a stable key per installation, work item, reader, source, version and claim. The outstanding list keeps one entry until a verified read receipt with the matching reader and change_key is recorded at or after availability. The other reader's list is unaffected. Running the report again is not acknowledgement. No alert is sent. Without a decision time the comparison remains unavailable.

### Which guidance applies?

A guidance statement names applies_to, effective and an optional expires. The start is inclusive and the end is exclusive. A literal * applies broadly. An explicitly marked exception for the current scope takes precedence while active. Supersedes lists earlier occurrence identifiers in the same scope. A later date alone cannot resolve disagreement. Active instructions that still disagree are returned for review. The report shows the guidance references and wording. It cannot establish that a partner followed them.

### Which earlier path deserves another look?

A newly available verified fact can carry a reopens list of alternative claim identifiers. The report keeps only alternatives supported by a verified original available to this reader at the original decision. Look up the earlier reason, then the new source and arrival time in the private record. This is an explicit evidence link. The reviewer still judges whether the change warrants different advice.

### Did the intended filing happen?

A choice with filing_requested true specifies the destination and content_sha256. A delivery receipt alone leaves the result unverified. A destination inspection is an outcome with effect scope, instruction pointing to that choice, destination, observed_at, complete and records. Each record supplies destination, record_id and content_sha256. Observations must follow the instruction and be recorded by the review time. Use the latest visible inspection. Ties need investigation.

No visible instruction leaves intent unresolved. An incomplete inspection is partial. A complete inspection of the intended destination can show a match, absence, duplicate matches or an unexpected effect. Repeated copies of the same destination record count once. The private result includes the number of unexpected records even when duplicates exist. None of these findings authorises a retry. A later complete observation can replace an earlier finding of absence.

## Did the owner need less help?

Use the existing owner-effort/1 format for permitted observations of real work. The command reads a file only. Supply an even number of distinct local dates, sorted automatically into two equal windows. The same event identifier cannot add effort twice. Count all interventions over all decisions in each window, with raw counts and unknown outcomes. A missing day within a window or incomplete coverage suppresses its rate. A gap between windows prevents comparison. Different case proportions, missing outcomes, no decisions, worsening outcome rates or an unintended write prevent a favourable finding. Review both the effort and the actual outcomes. A lower rate cannot establish that training caused an improvement. Keep production observations out of the staging test container.

## Can a separate installation recover its own records?

Use recovery-inventory/1 for staging. Supply complete, permitted source, target and restored inventories. Each has an installation identifier and separate lists of unique SHA-256 fingerprints of private records and installation-specific grants. Use the same fingerprint convention across installations. Include no raw grants or credentials. The restored installation must equal the target and differ from the source. The source and target each need a nonempty record inventory.

The report counts missing and additional target entries after recovery and detects source entries present in either target inventory. Empty grant lists limit what was tested. A clean comparison establishes agreement of the supplied lists only. A real restore, direct access checks, an independent fresh conversation and evidence that the partners used the findings remain separate acceptance work.
