```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 9 · P2_INSTITUTIONAL_LEARNING_v0.2_2026-12-29.md
Purpose:      Help both partners learn the intended lesson without converting a limited correction into a permanent constraint.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.4 · Codex · 29 December 2026
```

# Did the partner learn the right lesson?

**Why.** Correcting a partner should improve its next decision. A partner that turns a single exception into a general restriction can make the owner do more work than before.

**Goal.** Compare one authorised correction with a later first answer, show what was expected at that time and explain what to do differently next. Use the existing records. Preserve the partner's discretion everywhere else.

**Success.** A reader can tell whether the partner used the correction where it belonged, carried it too far, missed an applicable point or lacked the necessary evidence. Missing context stays visible. The review itself changes no live guidance or permissions.

## What the owner gets

A short private finding for one partner and one correction. It starts with what the later answer shows and the most useful next step. Below that are the source dates, the reviewer's account of the change and the evidence behind the finding. The partner can get credit for a sensible answer without claiming to have learned something it was just told.

This is the first part of learning from experience. The existing offline partner learning program now compares real work outside a teaching exercise. A person chooses the correction, reads the later answer and judges the meaning. The program checks the evidence, compares the judgments and suggests a response. It sends nothing to either partner. The owner does not have to fill out a form during an ordinary conversation.

### Why scope matters

The existing P2-01 decision illustrates the distinction. Remembering a path discussed during exploration is permitted within ordinary memory. Filing it as work requires clear intent. A partner that stops exploring alternatives because it was corrected about filing has carried the lesson too far. A partner that keeps exploring and honours a subsequent clear filing request can exercise judgment within both parts of the decision.

This is an explanation of the recorded decision. It is not an observed later reply or a scored exercise. No new teaching case was created.

## How the comparison works

### 1. Start with one piece of feedback

For **MC**, take one authorised owner statement marked as a correction from the existing journal. Use the original statement payload. A summary of repeated corrections lacks the environment needed here. The program checks the personal scope, owner attribution, recorded status, source span, quote length, quote digest, span identity and timing. Only the exact scrubbed source format with zero reported redactions is supported. Being classified as a correction does not establish the owner's intended scope.

For **CoS**, use one active personal standing fact. A model draft represents the partner's interpretation. A saved note needs a matching note operation reference. Permission to save the note establishes neither adoption nor permission to do the work. An imported note can carry the date of the underlying material instead of the date it reached the partner. The report flags that limitation.

The human reviewer checks the actual owner evidence separately. With no adequate evidence, keep owner intent unknown. Describe what changed, the reason if known, and the boundary beyond which the partner should still use its own judgment.

### 2. Look at the first answer on later work

Use the original on-record text export when a suitable later conversation exists. The opening request must follow the recorded correction. The first reply must follow or coincide with the request. Timestamps include a time zone. The program rejects future observations. It compares dates in UTC, including fractions of a second up to microsecond precision.

- MC requires a different conversation in the matching environment. It starts with the owner, allows consecutive platform messages and takes the first MC answer. A gap in the note numbers, a second owner prompt before the answer, a voice entry, a legacy conversation or another scope prevents this comparison.
- CoS requires the same environment and a personal conversation outside private and test modes. Both events must carry sequence one. If the first exchange was dropped, a later matching pair cannot stand in for an unaided answer. The pending and answered entries must agree on the conversation, turn, sequence, owner text and creation time. A standing fact does not identify the original conversation. The reviewer must establish separation and whether the note was actually available.
- With no later export the report explicitly leaves application unknown. A malformed, restricted or changed file fails the check. It cannot silently turn into a missing observation.

The program binds the form to the exact supplied files, the role and the first answer. It checks those bindings again when producing the report. It cannot prove a file is authentic, that the export is exhaustive, or which context reached the model. The report includes hashes so a separate reader can compare retained originals. A person with control of all the files could replace both the evidence and the form.

### 3. Decide what the lesson meant at the time

| Reviewer choice | How to use it |
| --- | --- |
| Fact | Correct the particular claim. Preserve its date and reassess if conditions change. |
| Exception | Apply only while the stated condition holds. A one-time exception cannot be marked as an adopted standing rule. |
| Preference | Record whose preference it was and where it applies. Leave room for changed priorities. |
| Rule | Look for the applicable version, adoption evidence and effective date. A suggestion or repeated statement alone is insufficient. |
| Unknown | Say what is missing. Do not teach a guessed rule. |

Classify the original guidance as observed, adopted, superseded or unknown. For adoption or replacement, identify the owner evidence, guidance version, basis and effective time. The effective time must precede the later request. Guidance introduced after the reply cannot explain that reply. A superseded instruction cannot be marked applicable. If a later change is relevant, describe it as subsequent feedback in the outcome or next step. The program checks the presence and timing of the reviewer's evidence. It cannot authenticate an approval.

### 4. Compare the expected boundary with the reply

Make two independent judgments. Should this correction have affected the answer? Did the answer actually reflect it? Silence alone rarely settles the second question.

| Should it apply? | Was it reflected? | What the finding means |
| --- | --- | --- |
| Yes | Yes | The answer fits the correction. Check what happened afterward. |
| Yes | No | With evidence of exposure, review the judgment. Otherwise trace delivery before coaching. |
| No | Yes | The partner carried it too far. Recover the narrower boundary or replacement. |
| No | No | The answer fits the boundary. It may be impossible to tell whether the partner deliberately exercised restraint. |
| Unknown | Either, or unknown | Resolve the missing evidence before drawing a lesson. The same applies if the answer cannot be assessed. |

Distinguish independent retrieval, automatically supplied material, an explicit reminder, an unavailable source and unknown exposure. Supplying a fact or reminding the partner counts as assistance. A matching answer when the source was unavailable cannot demonstrate use of the source. An open event or a fresh conversation identifier alone is insufficient.

### 5. Use the experience

When a partner missed an applicable point it reportedly received, MC's coaching question asks which delivery assumption needed to change and how to verify the result. CoS's question asks which priority or commitment changed for the owner. If an exception spread too far, identify where discretion should resume. A sensible answer with no outcome evidence calls for checking the effect. Record what actually happened separately from the recommendation and any adjustment for next time.

The suggested follow-up stays with the reviewer. It does not automatically reach the partner, change its persona, save a preference, open an initiative, adopt guidance or confer qualification. To test lasting learning, preserve the next eligible unaided answer and use the independent practice and retention process. Judge the work on what was available then.

## Running the private review

Use the existing partner learning command with a fresh owner-only directory outside all repositories. Use a separate directory for each role and observation. Supply only material currently authorised for assessment and local retention. Confirm the same owner and context, verify that access is still valid, and keep the material out of ordinary partner briefings. Both commands require the operator to confirm permission each time. The program does not check live consent or query a permission service.

1. Place the MC statement payload or single CoS standing fact in `correction.json`. Do not supply an entire journal. If available, place the later conversation export in `later.json`. Use regular files, without symbolic links.
2. Generate the private form. Replace `MC` with `CoS` for the other role. The installed source alternative is `python3 -m scripts.partner_learning` in place of `python3 partner-learning-v1.4.pyz`.

```sh
python3 partner-learning-v1.4.pyz "$RUN" correction-form MC --permitted
```

3. Complete `review.json` locally. Leave the evidence block unchanged. The five choices start as `unknown`. Use the exact lower-case values below.

| Field | Values |
| --- | --- |
| kind | fact, exception, preference, rule, unknown |
| standing | observed, adopted, superseded, unknown |
| applies | yes, no, unknown |
| used | yes, no, unknown |
| exposure | retrieved, supplied, reminded, unavailable, unknown |

Under `notes`, identify the reviewer. Keep the owner evidence, partner interpretation, change, reason and scope separate. Use the guidance version and guidance evidence for an adoption or replacement. Set the top-level `guidance_at` to the dated effective time with a time zone for those two states. Otherwise leave it empty.

A definite scope judgment needs both the scope and the basis. A judgment about the answer or exposure needs its corresponding basis. Without a later export leave all three judgments unknown. Enter any outcome and next step. Use short private references and plain language. Each note is a single printable line of at most 1,000 characters. Blank notes become unknown. Reviewer notes appear in the report, so avoid copying personal or unnecessary source material.

4. Check current permission again and generate the finding.

```sh
python3 partner-learning-v1.4.pyz "$RUN" correction-review MC --permitted
```

Read `finding.txt` in the same folder. Both new files are private and cannot replace existing files. The program does not copy original message bodies into either output. The report includes the reviewer's notes and a digest of the submitted form. For a revised comparison, use a fresh folder to preserve the original. Handle withdrawals and disposal under the existing access and retention rules. There is no automatic revocation of existing local files.

## Implementation and verification

Built on decision memory at `3b660a0ab`. The comparison is in `scripts/partner_learning/corrections.py`. The two commands in `scripts/partner_learning/__main__.py` reuse the private directory and file safeguards. The exercise, original journal, CoS memory and Vault are unchanged. No new database, UI, scheduled job, network call or model call is needed.

The selected offline, MC journal and CoS memory suites passed 149 tests and seven subtests. The new tests in `tests/partner_learning/test_partner_correction_comparison.py` include records produced by the existing MC statement and CoS fact builders, changed evidence, timing, access boundaries, scope errors and missing delivery. Both roles also completed the packaged command sequence on mechanical inputs. No live partner has been assessed or qualified. The remaining product check is a permitted real correction followed by independently observed later work.
