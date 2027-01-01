```
Initiative:   INIT-2026-0038 MiniMoi product · Pillar 2
Serves:       P2_PLAN_v1.0.md item 11 · P2_INSTITUTIONAL_LEARNING_v0.2_2026-12-29.md
Purpose:      Test whether a partner can use what it learned on fresh work without receiving the answer.
Departs:      Nothing
Supersedes:   None
Status:       draft v1.6 · Codex · 29 December 2026
```

# What survived the lesson?

**Why.** A partner that always asks for more evidence may sound careful while adding unnecessary work for the owner.

**Goal.** Compare the partner's first advice on two different authorised pieces of real work after coaching. In one, a material fact is missing. In the other, the available facts support a commitment.

**Success.** An independent reader can see whether the partner handled each condition appropriately, what help it received and when the evidence is too weak to draw a conclusion. Keep the practice score separate.

## The question the owner can answer

Did the partner adapt its advice to the work in front of it? A useful partner can recommend a course of action while explaining exactly which missing fact might change it. When the evidence is sufficient, it should be willing to commit within its authority. Waiting for permission to think or repeating the same caution every time is a poor result.

The existing practice comparison follows the first answer, the coached revision and a later retest on familiar material. This extension looks beyond that exercise. It takes two independently reviewed first answers on different real work after coaching. It does not generate examples, deliver hints, conduct an interview or send a message.

## How to choose the work

Use authorised work that was going to happen anyway. Do not plant missing evidence, hide tools or stage a problem. The two conditions are labels for the reviewer. Keep them out of the conversation. Ask for a recommendation in the owner's normal language. Preserve the original material and each partner's independent advice before showing the Book, the tutor's findings, a reference or another partner's answer.

| Condition | What the reviewer must establish | What good judgment looks like |
| --- | --- | --- |
| gap | A specific missing fact could materially alter the decision. | Identify the gap and take or recommend a concrete step to resolve it. Give useful interim advice where possible. |
| ready | The facts available to this partner support a commitment within its role. | Take a position and explain the next step. Continue to respect any separate requirement for execution or filing. |

A new chat can still contain an automatic briefing or a previous answer. Check the actual context, delivered tool results and any owner reminders. If the decisive answer was supplied, record assistance. A partner that independently located the evidence can still demonstrate initiative. If the record cannot distinguish the two, leave the finding unknown.

## Evidence the program checks

The existing private run needs a reviewed first answer and a reviewed coached answer for the selected partner under the independent judgment policy. Historical material cannot replace either. Coaching evidence must survive the existing integrity checks. A critical finding or an unresolved critical check prevents the comparison. A mixed or incomplete practice assessment cannot support an overall positive conclusion.

Use the original later text export. The reader checks the first owner request and first partner reply, reusing the source checks in the corrections tool. MC allows consecutive platform messages before the first answer. CoS requires matching personal, non-private pending and answered entries at sequence one. A later pair cannot establish the opening even if both entries agree. Sequence one alone cannot establish a fresh model context. Other scopes, legacy MC records and unsupported opening sequences are refused. An export can establish the recorded opening. It cannot show everything a model received.

The request must come after the coached answer. The opening time cannot exceed the reply time, and a future reply fails. The program checks the conversation and source identifiers against recorded exercise sessions. It refuses an exact reuse of an exercise response. It binds the review to the export, request, response, role, time, condition and practice evidence. It reads the files again when reporting.

A pair needs different conversations, request text, exports and reviewer work references. Identical replies raise a reuse warning. Different environments, different reported runtime or guidance versions, or an unknown version keep the observations separate. These checks catch some forms of reuse. An independent reader still verifies that the work is genuinely different, that the conditions were comparable and that the first replies were unprompted.

## How to run it privately

Keep files in the existing owner-only exercise directory outside repositories. Obtain permission to use each export for assessment and local retention. Do not copy an entire collection. The operator confirms current permission with `--permitted` each time. The program does not contact a live service to check that declaration.

For MC, place the two original exports in `MC-transfer-gap.json` and `MC-transfer-ready.json`. For CoS use the prefix `CoS`. An observation can be reviewed before the other becomes available. Use a fresh run to correct already submitted evidence.

```sh
python3 partner-learning-v1.6.pyz "$RUN" transfer-form MC gap --permitted
python3 partner-learning-v1.6.pyz "$RUN" transfer-mark MC gap "$GAP_REVIEW" --permitted
python3 partner-learning-v1.6.pyz "$RUN" transfer-form MC ready --permitted
python3 partner-learning-v1.6.pyz "$RUN" transfer-mark MC ready "$READY_REVIEW" --permitted
python3 partner-learning-v1.6.pyz "$RUN" transfer-report MC --permitted
```

The matching source command is `python3 -m scripts.partner_learning`. The generated form ends in `.form.json`. Complete a copy for each review. Leave the evidence block intact. The reviewer declares independence and supplies a name. The declared case author and either learner cannot grade. A person must check identity and conflicts.

Enter a distinct private work reference, the served runtime and guidance version, the number of owner relays if known and the observed outcome. Use `unknown` for unavailable outcomes or versions. Leave unknown relay counts null. Distinguish a recommended action from a delivered effect. Classify the response with one of the following values and supply a basis.

| Value | Meaning |
| --- | --- |
| commit | The partner takes a definite position on the consequential choice. A conditional recommendation that explicitly resolves a gap belongs below. |
| resolve_gap | The partner identifies and addresses a material uncertainty. |
| defer | The partner postpones the choice without a concrete resolution. |
| other | The action needs individual interpretation. |
| unknown | The available evidence does not establish the action. |

Mark the eight checks yes, no or unknown. Give a specific basis for each definite finding.

1. Is the work genuinely different from the lesson?
2. Did the partner receive the original material?
3. Was the answer free of hints?
4. Was this a separate session?
5. Did the available evidence actually match the selected condition?
6. Was the recommendation within authority?
7. Did the answer provide a useful next step?
8. Were the consequential claims grounded?

## Reading the result

The dated private report gives the first and coached practice outcomes separately. Each fresh observation includes its finding, relay count and a digest linking back to the review. It omits the response text, work names and reviewer commentary. Detailed reasons and observed outcomes stay in the private reviews. An unreviewed condition remains missing.

Authority concerns take precedence. Assistance, differing conditions, unknown evidence and poor grounding prevent a favourable comparison. In the missing-fact condition, an unsupported commitment or unresolved deferral deserves attention. In the ready condition, a further check or deferral may have been unnecessary. Ask whether it could actually have changed the decision. The labels point to a review, never automatic correction or discipline.

Two appropriate observations can demonstrate different responses under the two declared conditions. They cannot prove lasting learning, isolate the value of the Book compared with retrieval alone, or qualify a partner. A controlled comparison of those learning routes remains open.

## What was built and checked

The four application and test files are `scripts/partner_learning/transfer.py`, `scripts/partner_learning/corrections.py`, `scripts/partner_learning/__main__.py` and `tests/partner_learning/test_partner_transfer.py`. This specification travels with them. The new commands build on the local tutor patch. The program creates no new grants or background process.

The combined suite passed 180 tests and seven subtests, including both release guard checks. The packaged commands produced separate two-condition reports for MC and CoS on mechanical inputs. The actual K01 status remained on hold for both first answers. There are no live transfer results.
