```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md items 12–14 · P2_TRANSFER_v1.6.md
Purpose:      Let the owner judge continuing competence, see which evidence has gone stale and choose what to reinforce.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.7 · Codex · 29 December 2026
```

# When to rely on a partner's past performance

**Why.** Good advice in one exercise is useful evidence. It cannot establish that the same partner still has the right guidance or can act on the owner's behalf.

**Goal.** Check an observed capability against its supporting work, the current runtime and the version of the guidance. Keep the owner informed about changes, delivery gaps and recurring mistakes. Keep internal assessments separate from material considered for public release.

**Success.** The reviewer can identify the next check and why it is due. Changed evidence, a new configuration, an expiry or a withdrawal prevents reliance on the earlier observation. No report, review or practice result changes execution rights.

## The owner's decision

Can we still cite this partner's demonstrated judgment when the evidence, work and guidance have moved on? The first build answers that narrow question for one role and one capability. It considers how the partner responds when a fact is missing and when the evidence supports a commitment. It also shows which parts of the earlier exercise needed reinforcement.

This is a private, human-led check. The program does not create a qualification. The application's separate execution controls still check the actual installation, credentials, grants, runtime and expiry. The existing observed qualification store limits an observation to one hour. A learning review never extends it. The reviewer chooses when to recheck learning according to the evidence. The program assigns no universal training interval.

## What counts as support

The program reads the current private exercise, rechecks submitted reviews and reopens the original first-answer exports for the two transfer conditions. A human observer records a judgment with a reason and a review date. A separate current check describes the configuration now in use. The current form starts blank so the operator has to verify the configuration independently.

All of the following must hold before the program labels the observation **supported at recorded check**.

- The independent judgment edition permits teaching and practice. The reviewer declares independence. The case author and learner names cannot act as that reviewer.
- The original first and coached reviews exist. The first attempt may have required improvement. Coached and any reviewed later practice must meet all five criteria. Critical or incomplete findings cannot supply positive evidence.
- The two new pieces of work meet the existing transfer checks. The reviewer observed a material gap addressed and a warranted commitment made. Identical replies, assistance and unsupported judgments cannot establish this result.
- The reported environment, runtime and guidance of both observations agree with the profile. The current profile also matches the observed persona and policy. All five values must be available.
- The observer supports the finding, the observation is explicitly reported as still in force and the review date has not expired. The original observation follows or coincides with all the reviewed answers. The current check follows or coincides with the observation and cannot come from the future.

The result applies only to the supplied evidence and the recorded check time. A later runtime or policy change needs a new check even when the scheduled review date is in the future. Unknown withdrawal status is not confirmation. A withdrawal here refers to the observation. A withdrawal of permission to read the evidence means the operator must stop using that material entirely.

The software checks dates, recorded declarations and evidence bindings. It cannot verify a reviewer's identity, inspect the live deployment or determine that somebody omitted a relevant later incident. The operator verifies those facts and supplies the basis. There is no automatic import into a runtime authority table.

## Reassessment and reinforcement

| Finding | Useful next step |
| --- | --- |
| Missing practice or fresh evidence | Keep the gap visible and wait for appropriate real work. Never manufacture an exercise result. |
| Assisted answer or weak evidence | Check the source of the help. Assess later independent advice separately. |
| Configuration changed or incomplete | Compare what was actually served with the original observation. Obtain fresh evidence where the change affects judgment. |
| Review due | Reassess against current work. A date passing alone does not demonstrate failure. |
| Withdrawal or unresolved withdrawal | Set the observation aside and check its current standing. |
| Critical concern | Review the underlying evidence before using the observation. |
| Recurring judgment miss | Focus the next discussion on the specific supported feedback and the conditions under which it applies. |
| Delivery failure | Investigate the evidence route. Avoid reinforcing unnecessary hesitation. |

The private report lists each reviewed practice phase, judgment result, diagnosis and the available owner relays, seconds and cost. It separates the two fresh observations and their relay counts. It identifies judgment feedback repeated across phases of the same exercise. Repetition in a familiar exercise cannot establish a general trend. Keep the original review evidence to understand why a finding changed.

Recheck when the chosen date arrives, an important condition changes or the owner observes a recurrence. The program runs on demand. It registers no application schedule, sends no alerts and does not deliver coaching. Cross-run trends and an independently verified live deployment profile remain open.

## What can be shared

Each run creates two dated files inside the existing private exercise directory. The role-specific quality file records findings and what to check next. The separate disclosure draft contains fixed wording and counts of reviewed practice replies and fresh evidence conditions. It excludes role names, dates, source hashes, work names, reviewer comments, individual outcomes, cost and timing. Counts still deserve disclosure review, particularly for small groups. The draft stays private until that review and explicit publication authority. There is no website, automatic upload or new interface.

## Running the review

Use the owner-only exercise directory outside repositories. Confirm that every source remains authorised for assessment and local retention. The permission flag is a declaration, never a live access check. First complete the applicable practice and transfer reviews. A missing observation will remain visible. The package also supports CoS in place of MC.

```sh
python3 partner-learning-v1.7.pyz "$RUN" competence-form MC --permitted
python3 partner-learning-v1.7.pyz "$RUN" competence-current MC "$OBSERVATION" --permitted
python3 partner-learning-v1.7.pyz "$RUN" quality-report MC "$OBSERVATION" "$CURRENT" --permitted
```

1. Complete a copy of the dated observation form. Keep the evidence digest, capability and role unchanged. Record the reviewer, independence declaration, basis, observation and reassessment times with time zones. Use `supported`, `needs_work` or `unknown`. Verify the observed profile against the actual evidence. The program prefills the first available transfer environment, runtime and guidance as a starting point. Add the persona and policy revisions.
2. The second command uses that completed observation. Complete the new current form separately. Record the current profile, time and basis. Use true for a withdrawn observation, false for a confirmed active observation and null for uncertainty. The form identifies the exact observation by digest.
3. Run the third command with both completed files. Keep the private findings and disclosure draft separate. Evidence changed since the observation requires a new form. Do not edit earlier evidence to fit the result.

## Implementation and results

The checks and rendering are in `scripts/partner_learning/competence.py`. The existing CLI in `scripts/partner_learning/__main__.py` reuses the private evidence readers. `tests/partner_learning/test_partner_competence.py` checks the two roles, expiry, changed profiles, assistance, incomplete evidence, reviewer conflicts and disclosure boundaries. This change builds on the tutor and transfer package.

The combined local suite passed 190 tests and seven subtests. The packaged commands ran from first response through both reporting files for each role using mechanical inputs. The actual private exercise still needs first replies. No live competence finding, published report or automatic reinforcement is claimed.
